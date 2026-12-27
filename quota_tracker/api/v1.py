"""The versioned API (``/api/v1``): usage by conversation, label and day, quota history.

For clients that keep their own view of the usage, such as the cockpit of a
server where coding agents run: it labels each conversation (its session, its
projects...) and reads the usage back by label. The dashboard does not use it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query
from fastapi import Path as PathParam
from fastapi.openapi.utils import get_openapi

from quota_tracker import __version__
from quota_tracker.api.costs import billed_output, row_cost
from quota_tracker.api.v1_models import (
    GroupBy,
    Labels,
    LabelsIn,
    ProviderStatus,
    QuotaPoint,
    QuotaReport,
    QuotaWindow,
    Status,
    UsageBucket,
    UsageReport,
)
from quota_tracker.config import AppConfig
from quota_tracker.daemon import DaemonService
from quota_tracker.db import PROVIDERS, apply_migrations, connect_db, list_provider_rows

_CACHE_WRITES = "(t.cache_write_5m_tokens + t.cache_write_1h_tokens)"
_LABEL_JOIN = (
    "LEFT JOIN session_labels l ON l.provider_id = s.provider_id "
    "AND l.conversation_id = s.conversation_id AND l.key = ?"
)


@contextmanager
def _database(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open the migrated database for one request."""

    conn = connect_db(str(db_path))
    try:
        apply_migrations(conn)
        yield conn
    finally:
        conn.close()


def _iso(value: str | None) -> str | None:
    """Return a stored timestamp as ISO 8601 in UTC (stores mix ``Z`` and offsets)."""

    if not value:
        return None
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


def _aggregates(config: AppConfig) -> str:
    """SQL selecting a usage bucket's sums over ``t`` (token rows) and ``s`` (sessions)."""

    output = billed_output("t.")
    return (
        "SUM(CASE WHEN t.total_tokens > 0 THEN 1 ELSE 0 END) AS requests, "
        "SUM(t.input_tokens + t.tool_tokens) AS input_tokens, "
        f"SUM(t.cached_tokens - {_CACHE_WRITES}) AS cache_read_tokens, "
        "SUM(t.cache_write_5m_tokens) AS cache_write_5m_tokens, "
        "SUM(t.cache_write_1h_tokens) AS cache_write_1h_tokens, "
        f"SUM({output}) AS output_tokens, "
        "SUM(t.reasoning_output_tokens) AS reasoning_tokens, "
        f"SUM(t.input_tokens + t.tool_tokens + t.cached_tokens + {output}) AS total_tokens, "
        "SUM(t.web_search_requests) AS web_search_requests, "
        "SUM(CASE WHEN t.speed = 'fast' THEN 1 ELSE 0 END) AS fast_requests, "
        f"SUM({row_cost(config.pricing, None, 't.')}) AS cost_usd, "
        "MIN(t.timestamp) AS first_at, MAX(t.timestamp) AS last_at"
    )


def _key(group_by: GroupBy, offset: int) -> str:
    """SQL for the key of a usage bucket."""

    shifted = f"datetime(t.timestamp, '{offset:+d} minutes')"
    return {
        "total": "NULL",
        "day": f"substr({shifted}, 1, 10)",
        "hour": f"substr({shifted}, 1, 13)",
        "provider": "t.provider_id",
        "model": "t.model_name",
        "conversation": "s.conversation_id",
        "subagent": "CASE WHEN s.subagent THEN 'subagent' ELSE 'main' END",
        "label": "l.value",
    }[group_by]


def _utc(moment: datetime | None) -> str | None:
    """A query's date as ISO 8601 in UTC (a date without offset is in UTC)."""

    if moment is None:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


def _filters(
    start: str | None,
    end: str | None,
    provider_id: str | None,
    conversation_id: str | None,
    labels: list[str],
) -> tuple[str, list[Any]]:
    """SQL conditions (and their parameters) selecting the token rows asked for."""

    where = ["1=1"]
    params: list[Any] = []
    for column, op, value in (
        ("datetime(t.timestamp)", ">= datetime(?)", start),
        ("datetime(t.timestamp)", "<= datetime(?)", end),
        ("t.provider_id", "= ?", provider_id),
        ("s.conversation_id", "= ?", conversation_id),
    ):
        if value is not None:
            where.append(f"{column} {op}")
            params.append(value)
    for label in labels:
        key, sep, value = label.partition("=")
        if not sep or not key or not value:
            raise HTTPException(status_code=422, detail="label must be key=value")
        where.append(
            "EXISTS (SELECT 1 FROM session_labels f WHERE f.provider_id = s.provider_id "
            "AND f.conversation_id = s.conversation_id AND f.key = ? AND f.value = ?)"
        )
        params += [key, value]
    return " AND ".join(where), params


def _bucket(row: sqlite3.Row) -> UsageBucket:
    """A usage bucket from one aggregated row (zeros when nothing matched)."""

    values: dict[str, Any] = {
        key: row[key] if key in _OPTIONAL else row[key] or 0 for key in row.keys()
    }
    values["key"] = values.pop("bucket")
    values["first_at"] = _iso(values["first_at"])
    values["last_at"] = _iso(values["last_at"])
    return UsageBucket.model_validate(values)


_OPTIONAL = {"bucket", "provider_id", "first_at", "last_at"}


def _conversation_labels(conn: sqlite3.Connection, items: list[UsageBucket]) -> list[UsageBucket]:
    """Attach its labels to each conversation's bucket."""

    out = []
    for item in items:
        rows = conn.execute(
            "SELECT key, value FROM session_labels WHERE provider_id = ? AND conversation_id = ? "
            "ORDER BY key, value",
            (item.provider_id, item.key),
        ).fetchall()
        labels: dict[str, list[str]] = {}
        for row in rows:
            labels.setdefault(row["key"], []).append(row["value"])
        out.append(item.model_copy(update={"labels": labels}))
    return out


def usage_report(
    conn: sqlite3.Connection,
    config: AppConfig,
    *,
    group_by: GroupBy,
    label_key: str | None,
    where: str,
    params: list[Any],
    offset: int,
    limit: int,
) -> UsageReport:
    """Aggregate the token rows matching ``where`` one way, and in total."""

    sums = _aggregates(config)
    source = "FROM token_usage_history t JOIN sessions s ON s.id = t.session_id"
    total = conn.execute(f"SELECT NULL AS bucket, {sums} {source} WHERE {where}", params).fetchone()
    if group_by == "total":
        return UsageReport(group_by=group_by, total=_bucket(total), items=[])
    join, join_params = ("", []) if group_by != "label" else (_LABEL_JOIN, [label_key])
    provider = "s.provider_id" if group_by == "conversation" else "NULL"
    groups = "s.provider_id, s.conversation_id" if group_by == "conversation" else "bucket"
    order = "bucket" if group_by in ("day", "hour") else "cost_usd DESC, total_tokens DESC, bucket"
    rows = conn.execute(
        f"SELECT {_key(group_by, offset)} AS bucket, {provider} AS provider_id, {sums} "
        f"{source} {join} WHERE {where} GROUP BY {groups} ORDER BY {order} LIMIT ?",
        [*join_params, *params, limit],
    ).fetchall()
    items = [_bucket(row) for row in rows]
    if group_by == "conversation":
        items = _conversation_labels(conn, items)
    return UsageReport(group_by=group_by, total=_bucket(total), items=items)


def _downsample(points: list[QuotaPoint], size: int) -> list[QuotaPoint]:
    """Keep at most ``size`` points: the highest reading of each slice of the history."""

    if len(points) <= size:
        return points
    step = len(points) / size
    slices = [points[int(i * step) : int((i + 1) * step)] for i in range(size)]
    return [max(chunk, key=lambda p: p.used_percent) for chunk in slices if chunk]


def quota_report(
    conn: sqlite3.Connection,
    *,
    start: str | None,
    end: str | None,
    provider_id: str | None,
    points: int,
) -> QuotaReport:
    """Every quota window read in the range, probes' and rollouts' readings together."""

    query = (
        "SELECT provider_id, quota_name, source, timestamp, used_percent, window_minutes, "
        "resets_at FROM quota_history WHERE used_percent IS NOT NULL"
    )
    params: list[Any] = []
    for clause, value in (
        (" AND datetime(timestamp) >= datetime(?)", start),
        (" AND datetime(timestamp) <= datetime(?)", end),
        (" AND provider_id = ?", provider_id),
    ):
        if value is not None:
            query += clause
            params.append(value)
    query += " ORDER BY provider_id, quota_name, datetime(timestamp)"
    windows: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for row in conn.execute(query, params).fetchall():
        windows.setdefault((row["provider_id"], row["quota_name"]), []).append(row)
    out = []
    for (provider, name), rows in windows.items():
        history = [
            QuotaPoint(
                timestamp=_iso(row["timestamp"]) or "",
                used_percent=row["used_percent"],
                resets_at=_iso(row["resets_at"]),
                source=row["source"],
            )
            for row in rows
        ]
        minutes = [row["window_minutes"] for row in rows if row["window_minutes"] is not None]
        out.append(
            QuotaWindow(
                provider_id=provider,
                quota_name=name,
                window_minutes=max(minutes) if minutes else None,
                latest=history[-1],
                points=_downsample(history, points),
            )
        )
    return QuotaReport(windows=out)


def _status(conn: sqlite3.Connection, service: DaemonService | None) -> Status:
    """The version, whether the scheduler runs, and when each provider was last read."""

    providers = []
    for row in list_provider_rows(conn):
        safe = row["config"].get("safe_options", {})
        providers.append(
            ProviderStatus(
                id=row["id"],
                enabled=row["enabled"],
                last_scan_at=safe.get("last_successful_sync_at"),
                last_probe_at=safe.get("last_successful_probe_at"),
                probe_error=safe.get("last_probe_error"),
            )
        )
    return Status(
        version=__version__,
        scheduler=service is not None and service.scheduler_running,
        scheduler_error=service.scheduler_error if service is not None else None,
        providers=providers,
    )


def _set_labels(conn: sqlite3.Connection, labels: Labels) -> None:
    """Replace one conversation's labels."""

    now = datetime.now(UTC).isoformat()
    with conn:
        conn.execute(
            "DELETE FROM session_labels WHERE provider_id = ? AND conversation_id = ?",
            (labels.provider_id, labels.conversation_id),
        )
        conn.executemany(
            "INSERT INTO session_labels(provider_id, conversation_id, key, value, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (labels.provider_id, labels.conversation_id, key, value, now)
                for key, values in labels.labels.items()
                for value in dict.fromkeys(values)
            ],
        )


def register_v1(
    app: FastAPI, *, db_path: Path, config: AppConfig, service: DaemonService | None
) -> None:
    """Wire the ``/api/v1`` routes onto the app."""

    @app.get("/api/v1/status")
    def status() -> Status:
        """The version, whether the scheduler runs, and when each provider was last read."""

        with _database(db_path) as conn:
            return _status(conn, service)

    @app.put("/api/v1/labels/{provider_id}/{conversation_id}")
    def put_labels(
        provider_id: str,
        conversation_id: Annotated[str, PathParam(max_length=200)],
        body: LabelsIn,
    ) -> Labels:
        """Replace the labels of one conversation (Claude Code session ID, Codex thread ID)."""

        if provider_id not in PROVIDERS:
            raise HTTPException(status_code=404, detail="provider not found")
        labels = Labels(
            provider_id=provider_id, conversation_id=conversation_id, **body.model_dump()
        )
        with _database(db_path) as conn:
            _set_labels(conn, labels)
        return labels

    @app.get("/api/v1/usage")
    def usage(
        group_by: GroupBy = "total",
        label_key: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        provider_id: str | None = None,
        conversation_id: str | None = None,
        label: Annotated[list[str] | None, Query()] = None,
        utc_offset_minutes: Annotated[int, Query(ge=-840, le=840)] = 0,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    ) -> UsageReport:
        """Token usage and its API-price cost, filtered, then grouped one way.

        ``label`` (repeatable, ``key=value``) keeps the conversations with all those
        labels; ``group_by=label`` groups by the values of ``label_key`` (a
        conversation with several counts in each, one without in the null bucket).
        Days and hours are shifted by ``utc_offset_minutes``.
        """

        if group_by == "label" and not label_key:
            raise HTTPException(status_code=422, detail="group_by=label needs label_key")
        where, params = _filters(_utc(start), _utc(end), provider_id, conversation_id, label or [])
        with _database(db_path) as conn:
            return usage_report(
                conn,
                config,
                group_by=group_by,
                label_key=label_key,
                where=where,
                params=params,
                offset=utc_offset_minutes,
                limit=limit,
            )

    @app.get("/api/v1/quotas")
    def quotas(
        start: datetime | None = None,
        end: datetime | None = None,
        provider_id: str | None = None,
        points: Annotated[int, Query(ge=2, le=2000)] = 200,
    ) -> QuotaReport:
        """Every quota window read in the range: its latest reading and its history."""

        with _database(db_path) as conn:
            return quota_report(
                conn, start=_utc(start), end=_utc(end), provider_id=provider_id, points=points
            )


def openapi_v1(app: FastAPI) -> dict[str, Any]:
    """The OpenAPI schema of the ``/api/v1`` routes alone: the versioned contract."""

    routes = [route for route in app.routes if getattr(route, "path", "").startswith("/api/v1/")]
    return get_openapi(title="quota-tracker usage API", version="1", routes=routes)
