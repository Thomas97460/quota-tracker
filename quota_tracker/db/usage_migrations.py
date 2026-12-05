"""Additive migrations for precise token usage, conversations and their labels.

Nothing is renamed or dropped: the existing columns keep their meaning, the new
ones detail them (``cached_tokens`` stays the whole cache: what was not written,
in 5-minute or 1-hour writes, was read).

- ``0008_precise_token_usage`` adds the cache writes (5-minute and 1-hour), the
  reasoning part of the output, web searches and the speed to every
  token row, filled for history from what was kept of each event; the
  conversation a session belongs to (Claude Code's session ID, shared by its
  subagents; Codex's thread ID); and the labels a client puts on conversations.
- ``0009_exact_codex_usage`` converts v0.2.10's Codex rows once: the rows of a
  rollout still on disk are dropped, to be read again exactly at the next scan
  (one row per model response); the others lose the repeated ``token_count``
  events v0.2.10 counted twice. Codex's output then excludes its reasoning, as
  every other provider's does, so the token kinds add up to the total. Claude
  events stored twice under two sessions keep their first copy, and the Claude
  and Codex transcripts are all read again once, to fill thinking tokens.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

PRECISE_USAGE_SQL = """
ALTER TABLE token_usage_history ADD COLUMN cache_write_5m_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE token_usage_history ADD COLUMN cache_write_1h_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE token_usage_history ADD COLUMN reasoning_output_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE token_usage_history ADD COLUMN web_search_requests INTEGER NOT NULL DEFAULT 0;
ALTER TABLE token_usage_history ADD COLUMN speed TEXT NOT NULL DEFAULT 'standard';
CREATE INDEX IF NOT EXISTS idx_token_usage_event
  ON token_usage_history(provider_id, external_event_id);
CREATE INDEX IF NOT EXISTS idx_token_usage_timestamp ON token_usage_history(timestamp);
CREATE INDEX IF NOT EXISTS idx_token_usage_session ON token_usage_history(session_id);

ALTER TABLE sessions ADD COLUMN conversation_id TEXT;
ALTER TABLE sessions ADD COLUMN subagent INTEGER NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS idx_sessions_conversation ON sessions(provider_id, conversation_id);

CREATE TABLE IF NOT EXISTS session_labels (
  provider_id TEXT NOT NULL,
  conversation_id TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (provider_id, conversation_id, key, value)
);

UPDATE token_usage_history SET
  cache_write_1h_tokens = COALESCE(
    json_extract(raw_data, '$.cache_creation.ephemeral_1h_input_tokens'), 0
  ),
  cache_write_5m_tokens = CASE
    WHEN json_type(raw_data, '$.cache_creation') = 'object'
      THEN COALESCE(json_extract(raw_data, '$.cache_creation.ephemeral_5m_input_tokens'), 0)
    ELSE COALESCE(json_extract(raw_data, '$.cache_creation_input_tokens'), 0)
  END,
  web_search_requests = COALESCE(
    json_extract(raw_data, '$.server_tool_use.web_search_requests'), 0
  ),
  speed = CASE WHEN json_extract(raw_data, '$.speed') = 'fast' THEN 'fast' ELSE 'standard' END
WHERE provider_id = 'claude';

UPDATE token_usage_history SET
  reasoning_output_tokens = reasoning_tokens + thoughts_tokens
WHERE provider_id != 'claude';

UPDATE sessions SET
  conversation_id = CASE
    WHEN instr(external_session_id, '/') > 0
      THEN substr(external_session_id, 1, instr(external_session_id, '/') - 1)
    ELSE external_session_id
  END,
  subagent = instr(external_session_id, '/') > 0
WHERE provider_id = 'claude';

UPDATE sessions SET conversation_id = substr(external_session_id, -36)
WHERE provider_id = 'codex' AND external_session_id LIKE 'rollout-%';

UPDATE sessions SET conversation_id = external_session_id WHERE conversation_id IS NULL;
"""

_TOKEN_COLUMNS = "input_tokens, output_tokens, cached_tokens, reasoning_tokens, total_tokens"

_CODEX_SPLIT_SQL = """
UPDATE token_usage_history SET
  output_tokens = MAX(0, output_tokens - reasoning_tokens),
  total_tokens = input_tokens + cached_tokens + MAX(0, output_tokens - reasoning_tokens)
    + reasoning_tokens,
  reasoning_output_tokens = reasoning_tokens
WHERE provider_id = 'codex'
"""

_CLAUDE_DUPLICATES_SQL = """
DELETE FROM token_usage_history
WHERE provider_id = 'claude'
  AND external_event_id LIKE 'msg%'
  AND rowid NOT IN (
    SELECT MIN(rowid) FROM token_usage_history
    WHERE provider_id = 'claude' GROUP BY external_event_id
  )
"""

_RESCAN_SQL = """
UPDATE providers SET config = json_set(config, '$.high_water_marks', json('{}'))
WHERE id IN ('claude', 'codex')
"""


def _drop_repeated_counts(conn: sqlite3.Connection, session_id: str) -> None:
    """Delete the rows of one Codex session that repeat the row just before them."""

    rows = conn.execute(
        f"SELECT id, {_TOKEN_COLUMNS} FROM token_usage_history "
        "WHERE session_id = ? ORDER BY timestamp, rowid",
        (session_id,),
    ).fetchall()
    previous: tuple[int, ...] | None = None
    for row in rows:
        counts = tuple(row[1:])
        if counts == previous:
            conn.execute("DELETE FROM token_usage_history WHERE id = ?", (row["id"],))
        previous = counts


def convert_codex_usage(conn: sqlite3.Connection) -> None:
    """Convert v0.2.10's Codex and Claude rows once (see the module's docstring)."""

    sessions = conn.execute(
        "SELECT id, metadata FROM sessions WHERE provider_id = 'codex'"
    ).fetchall()
    for row in sessions:
        source = json.loads(row["metadata"]).get("source_file")
        if isinstance(source, str) and Path(source).is_file():
            conn.execute("DELETE FROM token_usage_history WHERE session_id = ?", (row["id"],))
        else:
            _drop_repeated_counts(conn, row["id"])
    conn.execute(_CODEX_SPLIT_SQL)
    conn.execute(_CLAUDE_DUPLICATES_SQL)
    conn.execute(_RESCAN_SQL)
