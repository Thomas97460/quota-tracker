"""Normalized record dataclasses persisted by the DB layer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SessionRecord:
    """Normalized session row input."""

    provider_id: str
    external_session_id: str
    model_name: str
    project_path: str | None
    project_name: str | None
    created_at: str
    last_seen_at: str
    metadata: dict[str, Any]
    # The conversation the session's tokens count toward, as its CLI names it
    # (Claude Code's session ID, shared by its subagents; Codex's thread ID).
    # None: the external session ID itself.
    conversation_id: str | None = None
    subagent: bool = False


@dataclass(frozen=True)
class TokenUsageRecord:
    """Normalized token usage row input."""

    provider_id: str
    session_id: str
    external_event_id: str
    timestamp: str
    model_name: str
    source: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    thoughts_tokens: int
    tool_tokens: int
    total_tokens: int
    raw_data: dict[str, Any]
    # The detail of the counts above: the part of cached_tokens written to the
    # cache, for 5 minutes or 1 hour (the rest was read from it);
    # reasoning_output_tokens is the part of the output spent reasoning,
    # whichever column the provider counts it in (None: reasoning + thoughts).
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0
    reasoning_output_tokens: int | None = None
    web_search_requests: int = 0
    speed: str = "standard"


@dataclass(frozen=True)
class QuotaRecord:
    """Normalized quota row input."""

    provider_id: str
    quota_name: str
    source: str
    timestamp: str
    used_percent: float | None
    remaining_percent: float | None
    window_minutes: int | None
    resets_at: str | None
    raw_data: dict[str, Any]
