"""The versioned API (/api/v1) on a scan of the real extracts, and its committed schema."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from quota_tracker.api import create_app
from quota_tracker.api.v1 import _downsample, _iso, _utc, openapi_v1
from quota_tracker.api.v1_models import QuotaPoint
from quota_tracker.daemon import DaemonService
from quota_tracker.db import (
    QuotaRecord,
    apply_migrations,
    connect_db,
    get_provider_row,
    insert_quota,
    update_provider_row,
    write_transaction,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "transcripts"
SCHEMA = ROOT / "docs" / "api" / "openapi-v1.json"
MAIN = "989ff532-2b2c-498e-bba4-6a86281e4fd2"
ROLLOUT = "01a24594-5a83-70a2-b24c-c9310401b65e"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """The API on a database scanned from the real extracts, with one quota probe."""

    db = tmp_path / "db.sqlite3"
    conn = connect_db(str(db))
    apply_migrations(conn)
    for provider in ("claude", "codex"):
        row = get_provider_row(conn, provider)
        assert row is not None
        config = {**row["config"], "home_path": str(FIXTURES / provider)}
        update_provider_row(conn, provider, enabled=True, config=config)
    conn.commit()
    with write_transaction(conn):
        insert_quota(
            conn,
            QuotaRecord(
                "claude",
                "5h",
                "active_probe",
                "2026-12-05T10:00:00+00:00",
                30.0,
                70.0,
                300,
                "2026-12-05T12:00:00+00:00",
                {},
            ),
        )
    conn.commit()
    conn.close()
    DaemonService(str(db)).run_scan("all", full=True)
    return TestClient(create_app(db_path=db, config_path=tmp_path / "config.json"))


def test_labels_are_replaced_and_validated(client: TestClient) -> None:
    """A conversation's labels replace the ones it had; bad ones are refused."""

    path = f"/api/v1/labels/claude/{MAIN}"
    first = client.put(path, json={"labels": {"project": ["cockpit", "cockpit"], "need": ["n1"]}})
    assert first.status_code == 200
    assert first.json()["labels"] == {"project": ["cockpit", "cockpit"], "need": ["n1"]}
    client.put(path, json={"labels": {"project": ["quota-tracker"]}})
    usage = client.get("/api/v1/usage", params={"group_by": "conversation", "limit": 10}).json()
    main = next(item for item in usage["items"] if item["key"] == MAIN)
    assert main["labels"] == {"project": ["quota-tracker"]}
    assert main["provider_id"] == "claude"
    assert client.put("/api/v1/labels/nope/x", json={"labels": {}}).status_code == 404
    assert client.put(path, json={"labels": {"Bad Key": ["x"]}}).status_code == 422
    assert client.put(path, json={"labels": {"k": [""]}}).status_code == 422


def test_usage_total_adds_up(client: TestClient) -> None:
    """The kinds of tokens add up to the total, and a session gives its transcript's sums."""

    total = client.get("/api/v1/usage").json()["total"]
    kinds = ("input_tokens", "cache_read_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")
    assert sum(total[k] for k in kinds) + total["output_tokens"] == total["total_tokens"]
    assert total["web_search_requests"] == 2
    assert total["fast_requests"] == 1
    assert total["cost_usd"] > 0
    codex = client.get("/api/v1/usage", params={"conversation_id": ROLLOUT}).json()
    assert codex["total"]["total_tokens"] == 1689834
    assert codex["items"] == []


def test_usage_by_label_day_subagent_and_filters(client: TestClient) -> None:
    """Usage grouped by a label, a local day, main or subagent, filtered by labels."""

    client.put(
        f"/api/v1/labels/claude/{MAIN}",
        json={"labels": {"project": ["cockpit", "quota-tracker"], "session": ["s1"]}},
    )
    client.put(f"/api/v1/labels/codex/{ROLLOUT}", json={"labels": {"project": ["cockpit"]}})
    by_project = client.get(
        "/api/v1/usage", params={"group_by": "label", "label_key": "project"}
    ).json()["items"]
    tokens = {item["key"]: item["total_tokens"] for item in by_project}
    assert tokens["cockpit"] == tokens["quota-tracker"] + 1689834
    assert None in tokens
    session = {"label": ["session=s1"], "group_by": "day", "utc_offset_minutes": 240}
    days = client.get("/api/v1/usage", params=session).json()["items"]
    assert [item["key"] for item in days] == ["2026-12-05"]
    parts = client.get(
        "/api/v1/usage", params={"conversation_id": MAIN, "group_by": "subagent"}
    ).json()["items"]
    assert {item["key"] for item in parts} == {"main", "subagent"}
    for group in ("hour", "provider", "model"):
        answer = client.get("/api/v1/usage", params={"group_by": group, "limit": 2})
        assert answer.status_code == 200
        assert len(answer.json()["items"]) <= 2
    ranged = client.get(
        "/api/v1/usage",
        params={
            "start": "2026-12-05T00:00:00",
            "end": "2026-12-05T23:59:59Z",
            "provider_id": "codex",
        },
    ).json()["total"]
    assert ranged["total_tokens"] == 1689834
    none = client.get("/api/v1/usage", params={"label": ["session=none"]}).json()["total"]
    assert none["requests"] == 0 and none["first_at"] is None


def test_usage_refuses_bad_queries(client: TestClient) -> None:
    """A label without a value or a label grouping without its key is refused."""

    assert client.get("/api/v1/usage", params={"label": ["session"]}).status_code == 422
    assert client.get("/api/v1/usage", params={"group_by": "label"}).status_code == 422
    assert client.get("/api/v1/usage", params={"group_by": "week"}).status_code == 422


def test_quotas_merge_probes_and_rollouts(client: TestClient) -> None:
    """Each window has its latest reading and its history, from probes and rollouts."""

    windows = client.get("/api/v1/quotas", params={"points": 3}).json()["windows"]
    by_name = {(w["provider_id"], w["quota_name"]): w for w in windows}
    codex = by_name[("codex", "primary")]
    assert codex["window_minutes"] == 10080
    assert codex["latest"]["source"] == "rollout"
    assert len(codex["points"]) == 3
    assert by_name[("claude", "5h")]["latest"]["used_percent"] == 30.0
    only = client.get(
        "/api/v1/quotas", params={"provider_id": "claude", "start": "2026-12-05T00:00:00Z"}
    ).json()["windows"]
    assert [w["quota_name"] for w in only] == ["5h"]
    assert client.get("/api/v1/quotas", params={"end": "2026-01-01T00:00:00Z"}).json() == {
        "windows": []
    }


def test_status(client: TestClient) -> None:
    """The status says the version and when each provider was last read."""

    status = client.get("/api/v1/status").json()
    assert status["api"] == "v1"
    assert status["scheduler"] is False
    assert status["scheduler_error"] is None
    claude = next(p for p in status["providers"] if p["id"] == "claude")
    assert claude["last_scan_at"] is not None
    assert claude["probe_error"] is None


def test_existing_routes_hide_the_additions(client: TestClient) -> None:
    """The routes the dashboard reads show neither rollout snapshots nor new columns."""

    quotas = client.get("/api/quotas").json()["items"]
    assert {q["source"] for q in quotas} == {"active_probe"}
    latest = client.get("/api/quotas/latest").json()["items"]
    assert {q["source"] for q in latest} == {"active_probe"}
    session = client.get("/api/sessions").json()["items"][0]
    assert "conversation_id" not in session and "subagent" not in session


def test_helpers() -> None:
    """Timestamps come back in UTC; downsampling keeps each slice's peak."""

    assert _iso(None) is None
    assert _iso("2026-12-05 10:00:00") == "2026-12-05T10:00:00+00:00"
    assert _iso("2026-12-05T10:00:00.5Z") == "2026-12-05T10:00:00.500000+00:00"
    assert _utc(None) is None
    points = [
        QuotaPoint(timestamp=str(i), used_percent=float(i % 5), resets_at=None, source="x")
        for i in range(10)
    ]
    assert [p.used_percent for p in _downsample(points, 2)] == [4.0, 4.0]
    assert _downsample(points, 20) == points


def test_committed_schema_is_current(tmp_path: Path) -> None:
    """docs/api/openapi-v1.json is the schema of the routes (python scripts/openapi_v1.py)."""

    app = create_app(db_path=tmp_path / "db.sqlite3", config_path=tmp_path / "c.json")
    assert json.loads(SCHEMA.read_text()) == json.loads(json.dumps(openapi_v1(app)))
