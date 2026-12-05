"""Capture what quota-tracker shows its users, to compare two versions.

Run from a checkout, with that checkout's ``quota_tracker`` importable::

    python scripts/reference/capture.py OUT_DIR

It builds a throwaway home under ``/tmp/quota-tracker-reference`` holding the
transcripts of ``tests/fixtures/transcripts`` (sanitized extracts of real
Claude Code and Codex sessions), scans it with this checkout's CLI, records a
fixed set of quota snapshots, then writes to OUT_DIR:

- ``db.sql``: the resulting SQLite database, dumped;
- ``api/<name>.json``: the answer of every read-only route of the existing API;
- ``cli/<command>.txt``: the ``--help`` of every command and subcommand.

The reference of v0.2.10 lives in ``tests/snapshots/v0.2.10`` and
``tests/integration/test_upgrade_from_v0_2_10.py`` checks the current code
against it.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "transcripts"
HOME = Path("/tmp/quota-tracker-reference")

# Every GET route of the existing API (except /api/version, which asks GitHub),
# with the queries the dashboard sends.
ROUTES: dict[str, str] = {
    "health": "/api/health",
    "providers": "/api/providers",
    "quotas_latest": "/api/quotas/latest",
    "quotas_latest_claude": "/api/quotas/latest?provider_id=claude",
    "quotas": "/api/quotas",
    "quotas_codex_asc": "/api/quotas?provider_id=codex&order=asc",
    "quotas_claude_5h_range": (
        "/api/quotas?provider_id=claude&quota_name=5h"
        "&start=2026-12-03T00:00:00Z&end=2026-12-05T23:59:59Z"
    ),
    "quotas_downsampled": "/api/quotas?downsample=4&order=asc",
    "token_usage_provider": "/api/token-usage?group_by=provider",
    "token_usage_model": "/api/token-usage?group_by=model",
    "token_usage_session": "/api/token-usage?group_by=session",
    "token_usage_day": "/api/token-usage?group_by=day",
    "token_usage_hour_codex": "/api/token-usage?group_by=hour&provider_id=codex",
    "token_usage_claude_range": (
        "/api/token-usage?group_by=model&provider_id=claude"
        "&start=2026-12-03T00:00:00Z&end=2026-12-05T23:59:59Z"
    ),
    "token_usage_by_project": "/api/token-usage/by-project",
    "token_usage_by_project_claude": "/api/token-usage/by-project?provider_id=claude",
    "sessions": "/api/sessions",
    "sessions_codex": "/api/sessions?provider_id=codex",
    "config": "/api/config",
}

COMMANDS: list[list[str]] = [
    [],
    ["show-default-config"],
    ["config-path"],
    ["migrate"],
    ["config"],
    ["config", "show"],
    ["config", "set"],
    ["scan"],
    ["probe"],
    ["daemon"],
    ["serve"],
    ["install"],
    ["install-user-service"],
    ["install-script"],
]

# Quota snapshots as the active probes record them (the probes need live logins).
QUOTAS: list[tuple[str, str, str, float, int, str]] = [
    ("claude", "5h", "2026-12-03T08:00:00+00:00", 12.0, 300, "2026-12-03T12:00:00+00:00"),
    ("claude", "5h", "2026-12-03T10:00:00+00:00", 41.0, 300, "2026-12-03T12:00:00+00:00"),
    ("claude", "5h", "2026-12-04T09:00:00+00:00", 7.0, 300, "2026-12-04T13:00:00+00:00"),
    ("claude", "weekly", "2026-12-03T08:00:00+00:00", 30.0, 10080, "2026-12-08T05:00:00+00:00"),
    ("claude", "weekly", "2026-12-04T09:00:00+00:00", 38.0, 10080, "2026-12-08T05:00:00+00:00"),
    ("claude", "weekly", "2026-12-05T09:00:00+00:00", 45.0, 10080, "2026-12-08T05:00:00+00:00"),
    ("codex", "primary", "2026-12-05T09:40:00+00:00", 42.0, 10080, "2026-12-09T13:27:53+00:00"),
    ("codex", "primary", "2026-12-05T13:50:00+00:00", 51.0, 10080, "2026-12-09T13:27:53+00:00"),
]


def _env() -> dict[str, str]:
    """The environment of the throwaway home, this checkout first on the path."""

    return {
        **os.environ,
        "HOME": str(HOME),
        "PYTHONPATH": str(ROOT),
        "TZ": "UTC",
        "COLUMNS": "100",
        "NO_COLOR": "1",
    }


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run this checkout's CLI in the throwaway home."""

    return subprocess.run(
        [sys.executable, "-m", "quota_tracker", *args],
        env=_env(),
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _prepare_home() -> Path:
    """Copy the fixtures into a fresh home and return its database path."""

    shutil.rmtree(HOME, ignore_errors=True)
    shutil.copytree(FIXTURES / "claude", HOME / ".claude")
    shutil.copytree(FIXTURES / "codex", HOME / ".codex")
    return HOME / ".local" / "share" / "quota-tracker" / "quota-tracker.sqlite3"


def _record_quotas(db: Path) -> None:
    """Insert the fixed quota snapshots with this checkout's DB layer."""

    script = (
        "import json, sys\n"
        "from quota_tracker.db import QuotaRecord, connect_db, insert_quota, write_transaction\n"
        "conn = connect_db(sys.argv[1])\n"
        "with write_transaction(conn):\n"
        "    for p, name, ts, used, window, resets in json.loads(sys.argv[2]):\n"
        "        insert_quota(conn, QuotaRecord(p, name, 'active_probe', ts, used, 100.0 - used,"
        " window, resets, {'reference': True}))\n"
    )
    subprocess.run(
        [sys.executable, "-c", script, str(db), json.dumps(QUOTAS)],
        env=_env(),
        cwd=ROOT,
        check=True,
    )


def _answers(db: Path) -> dict[str, object]:
    """Ask every route of the API served on that database."""

    script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from fastapi.testclient import TestClient\n"
        "from quota_tracker.api import create_app\n"
        "client = TestClient(create_app(db_path=Path(sys.argv[1])))\n"
        "out = {}\n"
        "for name, path in json.loads(sys.argv[2]).items():\n"
        "    r = client.get(path)\n"
        "    out[name] = {'path': path, 'status': r.status_code, 'body': r.json()}\n"
        "print(json.dumps(out))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(db), json.dumps(ROUTES)],
        env=_env(),
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    answers: dict[str, object] = json.loads(done.stdout)
    return answers


def main() -> int:
    """Capture the database, the API's answers and the CLI's help into OUT_DIR."""

    out = Path(sys.argv[1]).resolve()
    db = _prepare_home()
    scanned = _cli("scan", "--full")
    if scanned.returncode != 0:
        print(scanned.stdout, scanned.stderr, file=sys.stderr)
        return 1
    _record_quotas(db)

    (out / "api").mkdir(parents=True, exist_ok=True)
    (out / "cli").mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    (out / "db.sql").write_text("\n".join(conn.iterdump()) + "\n")
    conn.close()
    for name, answer in _answers(db).items():
        (out / "api" / f"{name}.json").write_text(json.dumps(answer, indent=2) + "\n")
    for command in COMMANDS:
        shown = _cli(*command, "--help")
        name = "_".join(command) or "quota-tracker"
        (out / "cli" / f"{name}.txt").write_text(shown.stdout + shown.stderr)
    print(f"scan: {scanned.stdout.strip()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
