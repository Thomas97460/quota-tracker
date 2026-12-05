"""Codex provider implementation.

Each rollout (``~/.codex/sessions/**/rollout-*.jsonl``) is one thread. Its token
usage is read, most precise first:

- ``token_usage_record`` events (current Codex): one per model response, keyed by
  the response's ID, compactions included;
- otherwise ``token_count`` events: the usage of the last request, skipping the
  events that repeat it (Codex emits one again after a compaction or a rate-limit
  update, with the same cumulative total).

The rate limits each ``token_count`` event carries are kept as quota snapshots
(``source = 'rollout'``), next to the active probe's.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from quota_tracker.db import QuotaRecord, SessionRecord
from quota_tracker.providers.base import (
    PassiveSyncResult,
    ProviderMetadata,
    TokenDetail,
    normalize_quota,
    normalize_session,
    normalize_token_usage,
)
from quota_tracker.providers.http import get_json

_WHAM_URL = "https://chatgpt.com/backend-api/wham/usage"
_WHAM_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_FAST_TIERS = {"fast", "priority"}
_RATE_LIMIT_WINDOWS = ("primary", "secondary")


def _epoch_to_iso(value: Any) -> str | None:
    """Convert a Unix epoch integer (seconds) to an ISO 8601 string, or return None."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=UTC).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _count(usage: dict[str, Any], key: str) -> int:
    """Return one non-negative token count of a Codex usage object."""

    value = usage.get(key)
    return max(0, int(value)) if isinstance(value, int | float) else 0


def _parent_thread(source: Any) -> str | None:
    """Return the parent thread of a subagent's rollout, from its ``source``."""

    if not isinstance(source, dict):
        return None
    for value in source.values():
        if isinstance(value, dict):
            parent = value.get("parent_thread_id")
            if isinstance(parent, str) and parent:
                return parent
            found = _parent_thread(value)
            if found:
                return found
    return None


@dataclass
class _Rollout:
    """What one rollout says, read event by event."""

    path: Path
    model: str = "unknown"
    speed: str = "standard"
    cwd: str | None = None
    cli_version: str | None = None
    thread_id: str | None = None
    parent_thread_id: str | None = None
    subagent: bool = False
    last_ts: str | None = None
    last_total: dict[str, Any] | None = None
    usage: list[dict[str, Any]] = field(default_factory=list)
    quotas: list[QuotaRecord] = field(default_factory=list)
    last_limits: dict[str, tuple[Any, Any]] = field(default_factory=dict)

    @property
    def session_id(self) -> str:
        """The rollout's session ID: its file name (as v0.2.10 kept it)."""

        return self.path.stem

    def meta(self, event: dict[str, Any], payload: dict[str, Any]) -> None:
        """Read the thread's identity from its ``session_meta`` event."""

        self.cli_version = (event.get("cli") or {}).get("version") or payload.get("cli_version")
        self.cwd = payload.get("cwd") or self.cwd
        thread = payload.get("id")
        self.thread_id = thread if isinstance(thread, str) and thread else self.thread_id
        self.parent_thread_id = _parent_thread(payload.get("source"))
        self.subagent = self.parent_thread_id is not None or (
            isinstance(payload.get("source"), dict) and "subagent" in payload["source"]
        )

    def turn(self, payload: dict[str, Any]) -> None:
        """Read the model and the speed of the turn that starts."""

        self.model = (payload.get("model") or self.model) or "unknown"
        tier = payload.get("service_tier")
        self.speed = "fast" if isinstance(tier, str) and tier in _FAST_TIERS else "standard"

    def add_usage(self, event_id: str, timestamp: str, usage: dict[str, Any]) -> None:
        """Record one request's usage; the cache and the reasoning are split out."""

        cached = _count(usage, "cached_input_tokens")
        written = _count(usage, "cache_write_input_tokens")
        reasoning = _count(usage, "reasoning_output_tokens")
        output = max(0, _count(usage, "output_tokens") - reasoning)
        uncached = max(0, _count(usage, "input_tokens") - cached - written)
        total = usage.get("total_tokens")
        self.usage.append(
            normalize_token_usage(
                "codex",
                self.session_id,
                event_id,
                timestamp,
                self.model,
                raw_metadata={"kind": "token_count"},
                input_tokens=uncached,
                output_tokens=output,
                cached_tokens=cached + written,
                reasoning_tokens=reasoning,
                total_tokens=(
                    int(total)
                    if isinstance(total, int)
                    else uncached + cached + written + output + reasoning
                ),
                source="local_log",
                detail=TokenDetail(
                    cache_write_5m_tokens=written,
                    reasoning_output_tokens=reasoning,
                    speed=self.speed,
                ),
            )
        )

    def add_limits(self, timestamp: str, limits: dict[str, Any]) -> None:
        """Keep the rate-limit windows of one event, when they moved since the last one.

        Only Codex's own limit: a model's separate limit (named) is not a window of it.
        """

        if limits.get("limit_id") not in (None, "codex") or limits.get("limit_name"):
            return
        for name in _RATE_LIMIT_WINDOWS:
            window = limits.get(name)
            if not isinstance(window, dict) or window.get("used_percent") is None:
                continue
            state = (window.get("used_percent"), window.get("resets_at"))
            if self.last_limits.get(name) == state:
                continue
            self.last_limits[name] = state
            minutes = window.get("window_minutes")
            self.quotas.append(
                normalize_quota(
                    "codex",
                    name,
                    timestamp,
                    "rollout",
                    {"window": name, "plan_type": limits.get("plan_type")},
                    used_percent=float(window["used_percent"]),
                    window_minutes=int(minutes) if isinstance(minutes, int) else None,
                    resets_at=_epoch_to_iso(window.get("resets_at")),
                )
            )

    def session(self) -> SessionRecord:
        """The rollout's session row."""

        thread = self.thread_id or self.session_id[-36:]
        metadata: dict[str, Any] = {
            "cli_version": self.cli_version,
            "source_file": str(self.path),
            "thread_id": thread,
        }
        return normalize_session(
            "codex",
            self.session_id,
            self.model,
            self.cwd,
            Path(self.cwd).name if self.cwd else None,
            self.last_ts,
            self.last_ts,
            metadata,
            conversation_id=self.parent_thread_id or thread,
            subagent=self.subagent,
        )


def _token_count_usage(event: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Extract per-event Codex token usage from legacy and current log shapes."""

    direct = event.get("usage")
    if event.get("type") == "token_count" and isinstance(direct, dict):
        return direct
    info = payload.get("info")
    if payload.get("type") == "token_count" and isinstance(info, dict):
        for key in ("last_token_usage", "usage", "total_token_usage"):
            value = info.get(key)
            if isinstance(value, dict):
                return value
    return {}


def _repeats(rollout: _Rollout, payload: dict[str, Any]) -> bool:
    """Whether a ``token_count`` event repeats the cumulative total of the one before."""

    info = payload.get("info")
    total = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(total, dict):
        return False
    repeated = total == rollout.last_total
    rollout.last_total = total
    return repeated


def _read_event(rollout: _Rollout, event: dict[str, Any], index: int, records: bool) -> None:
    """Fold one rollout event into what the rollout says."""

    payload = CodexProvider._payload(event)
    kind = event.get("type")
    timestamp = event.get("timestamp") or datetime.now(UTC).isoformat()
    rollout.last_ts = event.get("timestamp") or rollout.last_ts
    if kind == "session_meta":
        rollout.meta(event, payload)
    elif kind == "turn_context":
        rollout.turn(payload)
    elif kind == "token_usage_record" and isinstance(payload.get("usage"), dict):
        event_id = payload.get("response_id") or f"{rollout.path}:{index}"
        rollout.add_usage(str(event_id), timestamp, payload["usage"])
    if isinstance(payload.get("rate_limits"), dict):
        rollout.add_limits(timestamp, payload["rate_limits"])
    if records or _repeats(rollout, payload):
        return
    usage = _token_count_usage(event, payload)
    if usage:
        event_id = sha256(
            (
                str(rollout.path) + str(event.get("id") or event.get("timestamp")) + str(index)
            ).encode()
        ).hexdigest()
        rollout.add_usage(event_id, timestamp, usage)


class CodexProvider:
    """Codex passive sync and active probe."""

    metadata = ProviderMetadata("codex", "Codex", "~/.codex", True, True)

    def __init__(self, home: str, include_archived: bool = True):
        """Initialize provider options."""

        self.home = Path(home).expanduser()
        self.include_archived = include_archived

    def _session_files(self) -> list[Path]:
        """Discover session files including archived files when enabled."""

        files = list(self.home.glob("sessions/**/*.jsonl"))
        if self.include_archived:
            files += list(self.home.glob("archived_sessions/*.jsonl"))
        return sorted(files)

    @staticmethod
    def _read_rollout(path: Path) -> tuple[_Rollout, int]:
        """Read one rollout; return it and how many of its lines were not JSON."""

        events: list[dict[str, Any]] = []
        failures = 0
        for line in path.read_text(errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                failures += 1
                continue
            if isinstance(event, dict):
                events.append(event)
        records = any(event.get("type") == "token_usage_record" for event in events)
        rollout = _Rollout(path)
        for index, event in enumerate(events):
            _read_event(rollout, event, index, records)
        return rollout, failures

    def _scan(self, hwm: dict[str, Any] | None = None) -> PassiveSyncResult:
        """Run full or incremental passive scan for Codex local data."""

        hwm = hwm or {}
        sessions = []
        usage: list[dict[str, Any]] = []
        quotas: list[QuotaRecord] = []
        marks = {}
        failures = 0
        for p in self._session_files():
            st = p.stat()
            key = str(p)
            prev = hwm.get(key)
            mark = {"path": key, "size": st.st_size, "mtime": st.st_mtime, "last_event_ts": None}
            if prev and prev.get("size") == st.st_size and prev.get("mtime") == st.st_mtime:
                marks[key] = mark
                continue
            rollout, bad = self._read_rollout(p)
            failures += bad
            sessions.append(rollout.session())
            usage.extend(rollout.usage)
            quotas.extend(rollout.quotas)
            mark["last_event_ts"] = rollout.last_ts
            marks[key] = mark

        for db_name in ("state_5.sqlite", "logs_2.sqlite"):
            db_path = self.home / db_name
            if db_path.exists():
                uri = f"file:{db_path}?mode=ro"
                conn = sqlite3.connect(uri, uri=True)
                conn.close()

        return PassiveSyncResult(sessions, usage, quotas, marks, failures)

    @staticmethod
    def _payload(event: dict[str, Any]) -> dict[str, Any]:
        """Return nested Codex event payload when present."""

        value = event.get("payload")
        return value if isinstance(value, dict) else {}

    def passive_scan_full(self) -> PassiveSyncResult:
        """Run full passive scan."""

        return self._scan({})

    def passive_scan_incremental(self, high_water_marks: dict[str, Any]) -> PassiveSyncResult:
        """Run incremental passive scan."""

        return self._scan(high_water_marks)

    def active_probe(self) -> list[QuotaRecord]:
        """Probe the WHAM endpoint for live Codex rate-limit data."""

        auth_path = self.home / "auth.json"
        if not auth_path.exists():
            return []
        try:
            auth = json.loads(auth_path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return []
        tokens = auth.get("tokens") or {}
        access_token = tokens.get("access_token") or ""
        if not isinstance(access_token, str) or not access_token:
            return []
        headers = {
            "Authorization": f"Bearer {access_token}",
            "User-Agent": _WHAM_USER_AGENT,
            "Accept": "*/*",
        }
        account_id = tokens.get("account_id")
        if isinstance(account_id, str) and account_id:
            headers["ChatGPT-Account-Id"] = account_id
        try:
            data = get_json(_WHAM_URL, headers=headers)
        except Exception:
            return []
        rate_limit = data.get("rate_limit")
        if not isinstance(rate_limit, dict):
            return []
        now = datetime.now(UTC).isoformat()
        records: list[QuotaRecord] = []
        for window_name in _RATE_LIMIT_WINDOWS:
            window = rate_limit.get(f"{window_name}_window")
            if not isinstance(window, dict):
                continue
            used_pct = window.get("used_percent")
            limit_secs = window.get("limit_window_seconds")
            reset_at = window.get("reset_at")
            records.append(
                normalize_quota(
                    "codex",
                    window_name,
                    now,
                    "active_probe",
                    {"window": window_name, "limit_window_seconds": limit_secs},
                    used_percent=float(used_pct) if used_pct is not None else None,
                    remaining_percent=(
                        round(100.0 - float(used_pct), 4) if used_pct is not None else None
                    ),
                    window_minutes=int(limit_secs) // 60 if limit_secs is not None else None,
                    resets_at=_epoch_to_iso(reset_at),
                )
            )
        return records
