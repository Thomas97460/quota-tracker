"""Precise usage: the logins the probes use, the one-time conversion, the upserts, the prices."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import patch

from quota_tracker.api.costs import row_cost
from quota_tracker.config import ModelPricing
from quota_tracker.db import (
    QuotaRecord,
    SessionRecord,
    TokenUsageRecord,
    apply_migrations,
    connect_db,
    insert_quota,
    insert_token_usage,
    run_maintenance,
    upsert_session,
    write_transaction,
)
from quota_tracker.db.usage_migrations import convert_codex_usage
from quota_tracker.providers.claude_ai import ClaudeAiProvider, _load_oauth_token, _token_detail
from quota_tracker.providers.codex import CodexProvider, _parent_thread

USAGE = {
    "five_hour": {"utilization": 12.0, "resets_at": "2026-12-05T12:00:00+00:00"},
    "seven_day": {"utilization": 40.0, "resets_at": "2026-12-08T05:00:00+00:00"},
}


def _db(tmp_path: Path) -> sqlite3.Connection:
    """A migrated database."""

    conn = connect_db(str(tmp_path / "db.sqlite3"))
    apply_migrations(conn)
    return conn


def _row(session_id: str, event: str, **counts: Any) -> TokenUsageRecord:
    """A token row with the given counts, zero elsewhere."""

    values = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
        "thoughts_tokens": 0,
        "tool_tokens": 0,
        "total_tokens": 0,
        **counts,
    }
    provider = values.pop("provider_id", "claude")
    return TokenUsageRecord(
        provider_id=provider,
        session_id=session_id,
        external_event_id=event,
        timestamp=values.pop("timestamp", "2026-12-05T10:00:00+00:00"),
        model_name="m",
        source="local_log",
        raw_data={},
        **values,
    )


def _session(conn: sqlite3.Connection, provider: str, external: str, source: str = "") -> str:
    """Insert a session and return its ID."""

    return upsert_session(
        conn,
        SessionRecord(provider, external, "m", None, None, "t", "t", {"source_file": source}),
    )


def test_claude_probe_uses_claude_code_login_without_cookie(tmp_path: Path) -> None:
    """With no claude.ai cookie, the quotas come from Claude Code's own login."""

    (tmp_path / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": " tok "}})
    )
    with patch("quota_tracker.providers.claude_ai.get_json", return_value=USAGE) as get:
        records = ClaudeAiProvider(str(tmp_path)).active_probe()
    assert {r.quota_name: r.used_percent for r in records} == {"5h": 12.0, "weekly": 40.0}
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer tok"
    assert get.call_args.args[0] == "https://api.anthropic.com/api/oauth/usage"


def test_claude_probe_prefers_the_cookie(tmp_path: Path) -> None:
    """A configured cookie is used as before, the login ignored."""

    (tmp_path / "quota_tracker_creds.json").write_text(
        json.dumps({"session_key": "sk", "organization_id": "org"})
    )
    (tmp_path / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "tok"}})
    )
    with patch("quota_tracker.providers.claude_ai.get_json", return_value=USAGE) as get:
        ClaudeAiProvider(str(tmp_path)).active_probe()
    assert "claude.ai/api/organizations/org/usage" in get.call_args.args[0]


def test_claude_login_file_shapes(tmp_path: Path) -> None:
    """A missing, broken or empty login gives no token."""

    assert _load_oauth_token(tmp_path) is None
    path = tmp_path / ".credentials.json"
    path.write_text("{nope")
    assert _load_oauth_token(tmp_path) is None
    path.write_text(json.dumps({"claudeAiOauth": {"accessToken": ""}}))
    assert _load_oauth_token(tmp_path) is None
    path.write_text(json.dumps(["x"]))
    assert _load_oauth_token(tmp_path) is None
    assert ClaudeAiProvider(str(tmp_path)).active_probe() == []


def test_claude_detail_without_ttl_split() -> None:
    """Older transcripts without the per-TTL split count their writes as 5-minute ones."""

    detail = _token_detail({"cache_creation_input_tokens": 7, "output_tokens_details": None})
    assert detail.cache_write_5m_tokens == 7
    assert detail.cache_write_1h_tokens == 0
    assert detail.reasoning_output_tokens == 0


def test_codex_probe_sends_the_account(tmp_path: Path) -> None:
    """The usage probe names the ChatGPT account of the login."""

    (tmp_path / "auth.json").write_text(
        json.dumps({"tokens": {"access_token": "a", "account_id": "acct"}})
    )
    answer = {"rate_limit": {"primary_window": {"used_percent": 5, "limit_window_seconds": 604800}}}
    with patch("quota_tracker.providers.codex.get_json", return_value=answer) as get:
        records = CodexProvider(str(tmp_path)).active_probe()
    assert get.call_args.kwargs["headers"]["ChatGPT-Account-Id"] == "acct"
    assert records[0].window_minutes == 10080


def test_codex_subagent_fast_turn_and_other_limits(tmp_path: Path) -> None:
    """A subagent thread counts toward its parent; fast turns and foreign limits are told apart."""

    events = [
        {
            "type": "session_meta",
            "payload": {
                "id": "child",
                "cli_version": "1",
                "source": {"subagent": {"thread_spawn": {"parent_thread_id": "parent"}}},
            },
        },
        {"type": "turn_context", "payload": {"model": "gpt", "service_tier": "fast"}},
        {
            "type": "token_usage_record",
            "timestamp": "2026-12-05T10:00:00Z",
            "payload": {"usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14}},
        },
        {
            "type": "event_msg",
            "timestamp": "2026-12-05T10:00:01Z",
            "payload": {
                "type": "token_count",
                "info": None,
                "rate_limits": {"limit_id": "other", "primary": {"used_percent": 3}},
            },
        },
    ]
    path = tmp_path / "sessions" / "rollout-x.jsonl"
    path.parent.mkdir()
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n\nnot json\n")
    result = CodexProvider(str(tmp_path)).passive_scan_full()
    session = result.sessions[0]
    assert session.subagent and session.conversation_id == "parent"
    row = result.token_usage[0]
    assert row["speed"] == "fast"
    assert row["external_event_id"].endswith(":2")
    assert result.quotas == []
    assert result.parse_failures == 1
    assert _parent_thread("vscode") is None
    assert _parent_thread({"subagent": "review"}) is None


def test_codex_conversion_reads_rollouts_on_disk_again(tmp_path: Path) -> None:
    """v0.2.10's rows of a rollout on disk are dropped; the others lose their repeats."""

    conn = _db(tmp_path)
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text("{}\n")
    with write_transaction(conn):
        on_disk = _session(conn, "codex", "rollout-on-disk", str(rollout))
        gone = _session(conn, "codex", "rollout-gone", str(tmp_path / "gone.jsonl"))
        counts = {"provider_id": "codex", "input_tokens": 5, "output_tokens": 3}
        insert_token_usage(conn, _row(on_disk, "a", reasoning_tokens=1, total_tokens=9, **counts))
        for event, minute in (("b", 1), ("c", 2), ("d", 3)):
            stamp = f"2026-12-05T10:0{minute}:00+00:00"
            extra = 1 if event == "d" else 0
            insert_token_usage(
                conn,
                _row(
                    gone,
                    event,
                    timestamp=stamp,
                    provider_id="codex",
                    input_tokens=5 + extra,
                    output_tokens=3,
                    reasoning_tokens=1,
                    total_tokens=9,
                ),
            )
        claude_a = _session(conn, "claude", "a")
        claude_b = _session(conn, "claude", "b")
        insert_token_usage(conn, _row(claude_a, "msg_1", output_tokens=1, total_tokens=1))
        conn.execute(
            "INSERT INTO token_usage_history(id, provider_id, session_id, external_event_id, "
            "timestamp, model_name, source, input_tokens, output_tokens, cached_tokens, "
            "reasoning_tokens, thoughts_tokens, tool_tokens, total_tokens, raw_data, created_at) "
            "VALUES ('dup', 'claude', ?, 'msg_1', 't', 'm', 'local_log', 0, 1, 0, 0, 0, 0, 1, "
            "'{}', 't')",
            (claude_b,),
        )
    convert_codex_usage(conn)
    rows = conn.execute(
        "SELECT session_id, external_event_id, output_tokens, total_tokens FROM "
        "token_usage_history WHERE provider_id = 'codex' ORDER BY external_event_id"
    ).fetchall()
    # The kinds add up to the total: input + cache + output without reasoning + reasoning.
    assert [(r[1], r[2], r[3]) for r in rows] == [("b", 2, 8), ("d", 2, 9)]
    claude = conn.execute(
        "SELECT session_id FROM token_usage_history WHERE external_event_id = 'msg_1'"
    ).fetchall()
    assert [r[0] for r in claude] == [claude_a]
    marks = conn.execute("SELECT config FROM providers WHERE id = 'codex'").fetchone()[0]
    assert json.loads(marks)["high_water_marks"] == {}
    conn.close()


def test_token_rows_are_refreshed_and_counted_once(tmp_path: Path) -> None:
    """A later read of an event updates it; an event already counted elsewhere is skipped."""

    conn = _db(tmp_path)
    with write_transaction(conn):
        first = _session(conn, "claude", "s1")
        second = _session(conn, "claude", "s2")
        insert_token_usage(conn, _row(first, "msg_x", output_tokens=1, total_tokens=1))
        insert_token_usage(conn, _row(first, "msg_x", output_tokens=812, total_tokens=812))
        insert_token_usage(conn, _row(second, "msg_x", output_tokens=5, total_tokens=5))
        insert_token_usage(conn, _row(second, "local-id", output_tokens=5, total_tokens=5))
    rows = conn.execute(
        "SELECT session_id, external_event_id, output_tokens FROM token_usage_history "
        "ORDER BY external_event_id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(second, "local-id", 5), (first, "msg_x", 812)]
    conn.close()


def test_rollout_snapshots_are_dropped_not_archived(tmp_path: Path) -> None:
    """Old rollout readings leave the history without joining the archive."""

    conn = _db(tmp_path)
    with write_transaction(conn):
        for source in ("rollout", "active_probe"):
            insert_quota(
                conn,
                QuotaRecord(
                    "codex",
                    "primary",
                    source,
                    "2020-01-01T00:00:00+00:00",
                    5.0,
                    95.0,
                    10080,
                    None,
                    {},
                ),
            )
    run_maintenance(conn)
    assert conn.execute("SELECT COUNT(*) FROM quota_history").fetchone()[0] == 0
    archived = conn.execute("SELECT point_count FROM quota_history_archived").fetchall()
    assert [r[0] for r in archived] == [1]
    conn.close()


def test_optional_prices_default_by_provider() -> None:
    """Cache writes and fast mode cost Anthropic's multiples unless set."""

    claude = ModelPricing(input_1m=4.0, output_1m=20.0, cached_1m=0.4).resolved("claude")
    assert (claude.cache_write_5m_1m, claude.cache_write_1h_1m) == (5.0, 8.0)
    assert claude.fast_multiplier == 6.0
    codex = ModelPricing(input_1m=2.0, cache_write_1h_1m=3.0, fast_multiplier=2.0).resolved("codex")
    assert (codex.cache_write_5m_1m, codex.cache_write_1h_1m, codex.fast_multiplier) == (
        2.0,
        3.0,
        2.0,
    )
    assert row_cost({"no-provider": ModelPricing()}) == "0.0"
