"""The parsers against sanitized extracts of real transcripts (tests/fixtures/transcripts).

Each session must give the same totals as its transcript, counted here
independently from the raw JSON: Claude one message per message ID (its last
line), Codex one model response per ``token_usage_record``.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from quota_tracker.providers.claude_ai import ClaudeAiProvider
from quota_tracker.providers.codex import CodexProvider

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "transcripts"
MAIN = "989ff532-2b2c-498e-bba4-6a86281e4fd2"
ROLLOUT = "01a24594-5a83-70a2-b24c-c9310401b65e"


def _lines(path: Path) -> list[dict[str, Any]]:
    """The JSON lines of a transcript."""

    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _claude_messages(path: Path) -> dict[str, dict[str, Any]]:
    """Each message's final usage, by message ID."""

    messages: dict[str, dict[str, Any]] = {}
    for event in _lines(path):
        message = event.get("message") or {}
        if "usage" in message:
            messages[message["id"]] = message["usage"]
    return messages


def _sums(rows: list[dict[str, Any]], session: str) -> Counter[str]:
    """Sum the parsed rows of one session (its subagents' included for a prefix)."""

    total: Counter[str] = Counter()
    for row in rows:
        if row["external_session_id"].startswith(session):
            for key, value in row.items():
                if isinstance(value, int) and not isinstance(value, bool):
                    total[key] += value
            total["fast"] += row["speed"] == "fast"
    return total


def test_claude_session_totals_match_its_transcript() -> None:
    """A Claude session counts each message once, with its cache writes and thinking."""

    result = ClaudeAiProvider(str(FIXTURES / "claude")).passive_scan_full()
    path = FIXTURES / "claude" / "projects" / "-home-dev-src-acme-api" / f"{MAIN}.jsonl"
    messages = _claude_messages(path)
    main = [row for row in result.token_usage if row["external_session_id"] == MAIN]
    got = _sums(main, MAIN)
    assert len(main) == len(messages) == 12
    assert got["input_tokens"] == sum(u["input_tokens"] for u in messages.values())
    assert got["output_tokens"] == sum(u["output_tokens"] for u in messages.values())
    reads = sum(u["cache_read_input_tokens"] for u in messages.values())
    writes_1h = sum(u["cache_creation"]["ephemeral_1h_input_tokens"] for u in messages.values())
    assert got["cache_write_1h_tokens"] == writes_1h
    assert got["cache_write_5m_tokens"] == 0
    assert got["cached_tokens"] == reads + writes_1h
    assert got["reasoning_output_tokens"] == sum(
        (u.get("output_tokens_details") or {}).get("thinking_tokens", 0) for u in messages.values()
    )
    assert got["reasoning_tokens"] == 0  # Claude's output already holds its thinking
    assert got["total_tokens"] == got["input_tokens"] + got["output_tokens"] + reads + writes_1h


def test_claude_subagents_belong_to_their_conversation() -> None:
    """Subagent transcripts are sessions of their own, in their parent's conversation."""

    result = ClaudeAiProvider(str(FIXTURES / "claude")).passive_scan_full()
    subagents = [s for s in result.sessions if s.subagent]
    assert len(subagents) == 2
    assert {s.conversation_id for s in subagents} == {MAIN}
    assert all(s.external_session_id.startswith(f"{MAIN}/agent-") for s in subagents)
    main = next(s for s in result.sessions if s.external_session_id == MAIN)
    assert main.conversation_id == MAIN and not main.subagent
    rows = _sums(result.token_usage, f"{MAIN}/")
    assert rows["cache_write_5m_tokens"] > 0  # the subagents' model writes 5-minute caches


def test_claude_synthetic_cases() -> None:
    """5-minute writes, fast mode, web searches, and a streamed message's final counts."""

    result = ClaudeAiProvider(str(FIXTURES / "claude")).passive_scan_full()
    synthetic = {
        row["external_event_id"]: row
        for row in result.token_usage
        if row["external_session_id"].startswith("5d0f3c1e")
    }
    cache5m = synthetic["msg_synthetic_cache5m"]
    assert cache5m["cache_write_5m_tokens"] == 12000
    assert cache5m["reasoning_output_tokens"] == 120
    streamed = synthetic["msg_synthetic_stream"]
    assert streamed["output_tokens"] == 812
    assert streamed["reasoning_output_tokens"] == 300
    assert streamed["speed"] == "fast"
    assert streamed["web_search_requests"] == 2
    assert streamed["cache_write_1h_tokens"] == 800


def test_codex_rollout_counts_each_model_response_once() -> None:
    """A current rollout gives exactly the sum of its token_usage_record events."""

    result = CodexProvider(str(FIXTURES / "codex")).passive_scan_full()
    path = next((FIXTURES / "codex").glob(f"sessions/**/*{ROLLOUT}.jsonl"))
    records = [
        event["payload"]["usage"]
        for event in _lines(path)
        if event.get("type") == "token_usage_record"
    ]
    got = _sums(result.token_usage, path.stem)
    assert got["total_tokens"] == sum(u["total_tokens"] for u in records)
    assert got["cached_tokens"] == sum(u["cached_input_tokens"] for u in records)
    assert got["input_tokens"] == sum(u["input_tokens"] - u["cached_input_tokens"] for u in records)
    reasoning = sum(u["reasoning_output_tokens"] for u in records)
    assert got["reasoning_tokens"] == got["reasoning_output_tokens"] == reasoning
    assert got["output_tokens"] == sum(u["output_tokens"] for u in records) - reasoning
    kinds = ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens")
    assert sum(got[k] for k in kinds) == got["total_tokens"]
    session = next(s for s in result.sessions if s.external_session_id == path.stem)
    assert session.conversation_id == ROLLOUT
    assert session.metadata["thread_id"] == ROLLOUT
    assert session.metadata["cli_version"] == "0.171.0"


def test_codex_older_rollout_skips_repeated_token_counts(tmp_path: Path) -> None:
    """Without records, each request is its token_count, the repeated ones skipped."""

    path = next((FIXTURES / "codex").glob(f"sessions/**/*{ROLLOUT}.jsonl"))
    events = [e for e in _lines(path) if e.get("type") != "token_usage_record"]
    older = tmp_path / "sessions" / path.name
    older.parent.mkdir(parents=True)
    older.write_text("\n".join(json.dumps(e) for e in events) + "\n")
    counts = [
        e["payload"]["info"]
        for e in events
        if (e.get("payload") or {}).get("type") == "token_count" and e["payload"].get("info")
    ]
    distinct, previous = [], None
    for info in counts:
        if info["total_token_usage"] != previous:
            distinct.append(info["last_token_usage"])
        previous = info["total_token_usage"]
    assert len(distinct) < len(counts)  # the extract holds repeated events

    rows = CodexProvider(str(tmp_path)).passive_scan_full().token_usage
    assert len(rows) == len(distinct)
    assert sum(r["total_tokens"] for r in rows) == sum(u["total_tokens"] for u in distinct)


def test_codex_rate_limits_become_rollout_quota_history() -> None:
    """Each moved rate-limit window of a rollout is a quota reading of its own source."""

    result = CodexProvider(str(FIXTURES / "codex")).passive_scan_full()
    assert result.quotas
    assert {q.source for q in result.quotas} == {"rollout"}
    assert {q.quota_name for q in result.quotas} == {"primary"}
    assert all(q.window_minutes == 10080 for q in result.quotas)
    used = [q.used_percent for q in result.quotas]
    assert len(used) == len(set(zip(used, (q.resets_at for q in result.quotas), strict=True)))
