"""Non-regression against v0.2.10: what its users see must not change.

``tests/snapshots/v0.2.10`` was captured by ``scripts/reference/capture.py``
on the v0.2.10 tag: a database that release built from the sanitized
transcripts of ``tests/fixtures/transcripts``, the answers of every read-only
route of its API on that database, and the ``--help`` of every command.

Upgrading that very database with the current code must give the same answers,
field for field, except for the numbers listed in ``CORRECTIONS`` (wrong in
v0.2.10, corrected and announced in the release notes); and every command must
print the same help.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from quota_tracker.api import create_app
from quota_tracker.paths import DEFAULT_DB_PATH

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "tests" / "snapshots" / "v0.2.10"
REFERENCE_DB = "/tmp/quota-tracker-reference/.local/share/quota-tracker/quota-tracker.sqlite3"

# The answers v0.2.10 got wrong, by route: JSON paths ("/"-separated; "*" or a
# glob matches keys or list items, "[key=value]" the list items whose key has
# that value) of the values the current code corrects. Everything else must be
# equal. Announced in the release notes:
# - Claude's cache writes are priced as writes (1.25x or 2x the input price for
#   5 minutes or 1 hour), no longer as reads (0.1x), and fast requests at the
#   fast-mode price: Claude's costs change, never its token counts.
# - Codex's repeated token_count events are no longer counted twice, and its
#   output no longer includes its reasoning (shown apart, as before): every
#   number of a bucket holding Codex rows may change.
# - The Claude and Codex transcripts are read again once after the upgrade, so
#   their high-water marks start over.
_COSTS = "items/*/*_cost"
_CODEX_SESSION = "73f9ceb1a2067bd5a4ab5d916d6bb616bf3c0612c64653b14e79fd128223a2ea"
_RESCAN = {
    "providers/[id=claude]/config/high_water_marks",
    "providers/[id=codex]/config/high_water_marks",
}
CORRECTIONS: dict[str, set[str]] = {
    "health": _RESCAN,
    "providers": _RESCAN,
    "token_usage_by_project": {"items/*/total_tokens", "total_tokens"},
    "token_usage_claude_range": {_COSTS},
    "token_usage_day": {_COSTS, "items/[bucket=2026-12-05]/*"},
    "token_usage_hour_codex": {"items/*/*_tokens", _COSTS},
    "token_usage_model": {_COSTS, "items/[bucket=gpt-6.2-astra]/*"},
    "token_usage_provider": {_COSTS, "items/[bucket=codex]/*"},
    "token_usage_session": {_COSTS, f"items/[bucket={_CODEX_SESSION}]/*"},
}
# Routes whose items v0.2.10 returns in no set order (no ORDER BY: SQLite's choice).
UNORDERED = {"quotas_latest", "quotas_latest_claude"}
# Pricing fields and model IDs added since the reference release. Their values
# are covered by test_config.py.
ADDITIONS: dict[str, dict[str, set[str]]] = {
    "config": {
        "config/pricing/*": {"cache_write_5m_1m", "cache_write_1h_1m", "fast_multiplier"},
        "config/pricing": {
            "claude:claude-haiku-4-5-20251001",
            "claude:claude-opus-4-1-20250805",
            "claude:claude-opus-4-20250514",
            "claude:claude-opus-4-5-20251101",
            "claude:claude-opus-5-6",
            "claude:claude-sonnet-4-20250514",
            "claude:claude-sonnet-4-5-20250929",
            "claude:claude-sonnet-5-6",
            "codex:chat-latest",
            "codex:gpt-4.1",
            "codex:gpt-4.1-mini",
            "codex:gpt-4o",
            "codex:gpt-4o-mini",
            "codex:gpt-5-search-api",
            "codex:gpt-5.2-pro",
            "codex:gpt-6-astra-healthcare",
            "codex:gpt-6-luna-healthcare",
            "codex:gpt-6.1-sol-healthcare",
            "codex:gpt-6.1-terra-healthcare",
            "codex:gpt-6.2-astra-healthcare",
            "codex:gpt-6.2-cyber",
            "codex:gpt-6.2-sol-healthcare",
            "codex:gpt-6.3-astra",
            "codex:gpt-6.3-astra-healthcare",
            "codex:gpt-6.3-astra-law",
        },
    },
}


def _reference(kind: str) -> list[Path]:
    """The reference files of one kind (``api`` or ``cli``)."""

    return sorted((REFERENCE / kind).iterdir())


@pytest.fixture(scope="module")
def upgraded(tmp_path_factory: pytest.TempPathFactory) -> tuple[TestClient, str]:
    """The API served on the v0.2.10 database, upgraded by the current code, and its path."""

    db_path = tmp_path_factory.mktemp("upgrade") / "quota-tracker.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.executescript((REFERENCE / "db.sql").read_text())
    conn.close()
    config_path = db_path.parent / "absent-config.json"
    return TestClient(create_app(db_path=db_path, config_path=config_path)), str(db_path)


def _matches(segment: str, key: str, item: Any) -> bool:
    """Whether a path segment selects this key (of a dict) or item (of a list)."""

    if segment.startswith("[") and segment.endswith("]"):
        field, _, wanted = segment[1:-1].partition("=")
        return isinstance(item, dict) and str(item.get(field)) == wanted
    return fnmatch(key, segment)


def _at(value: Any, path: list[str], change: Callable[[Any], Any]) -> Any:
    """Apply ``change`` to every value the path selects."""

    if not path:
        return change(value)
    head, rest = path[0], path[1:]
    if isinstance(value, list):
        return [
            _at(item, rest, change) if _matches(head, str(i), item) else item
            for i, item in enumerate(value)
        ]
    if isinstance(value, dict):
        return {
            key: _at(item, rest, change) if _matches(head, key, item) else item
            for key, item in value.items()
        }
    return value


def _without(added: set[str]) -> Callable[[Any], Any]:
    """Drop keys absent from the reference release."""

    def drop(value: Any) -> Any:
        """The dict without the added keys."""

        return {key: item for key, item in value.items() if key not in added}

    return drop


def _comparable(name: str, body: Any, *db_paths: str) -> Any:
    """The answer with the database paths and the corrected numbers blanked."""

    text = json.dumps(body)
    for db_path in db_paths:
        text = text.replace(json.dumps(db_path)[1:-1], "<db>")
    value = json.loads(text)
    if name in UNORDERED:
        value["items"] = sorted(value["items"], key=json.dumps)
    for dotted in CORRECTIONS.get(name, set()):
        value = _at(value, dotted.split("/"), lambda _: "<corrected>")
    return value


@pytest.mark.parametrize("reference", _reference("api"), ids=lambda p: p.stem)
def test_api_answers_as_v0_2_10(upgraded: tuple[TestClient, str], reference: Path) -> None:
    """Each route answers the upgraded database exactly as v0.2.10 did."""

    expected = json.loads(reference.read_text())
    client, db_path = upgraded
    answer = client.get(expected["path"])
    assert answer.status_code == expected["status"]
    name = reference.stem
    body = answer.json()
    for dotted, added in ADDITIONS.get(name, {}).items():
        body = _at(body, dotted.split("/"), _without(added))
    assert _comparable(name, body, db_path, str(DEFAULT_DB_PATH)) == _comparable(
        name, expected["body"], REFERENCE_DB
    )


@pytest.mark.parametrize("reference", _reference("cli"), ids=lambda p: p.stem)
def test_cli_help_as_v0_2_10(reference: Path, tmp_path: Path) -> None:
    """Every command prints the help v0.2.10 printed."""

    command = [] if reference.stem == "quota-tracker" else reference.stem.split("_")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT), os.environ.get("PYTHONPATH")])),
        "COLUMNS": "100",
        "NO_COLOR": "1",
    }
    shown = subprocess.run(
        [sys.executable, "-m", "quota_tracker", *command, "--help"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert shown.stdout + shown.stderr == reference.read_text()
