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
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from quota_tracker.api import create_app
from quota_tracker.paths import DEFAULT_DB_PATH

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "tests" / "snapshots" / "v0.2.10"
REFERENCE_DB = "/tmp/quota-tracker-reference/.local/share/quota-tracker/quota-tracker.sqlite3"

# Route name -> JSON paths (dot-separated, "*" for every list item) whose values
# v0.2.10 got wrong and the current code corrects. Everything else must be equal.
CORRECTIONS: dict[str, set[str]] = {}
# Routes whose items v0.2.10 returns in no set order (no ORDER BY: SQLite's choice).
UNORDERED = {"quotas_latest", "quotas_latest_claude"}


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


def _corrected(value: Any, path: list[str]) -> Any:
    """Blank the value at ``path`` (and under every list item for ``*``)."""

    if not path:
        return "<corrected>"
    head, rest = path[0], path[1:]
    if head == "*":
        return [_corrected(item, rest) for item in value]
    if isinstance(value, dict) and head in value:
        return {**value, head: _corrected(value[head], rest)}
    return value


def _comparable(name: str, body: Any, *db_paths: str) -> Any:
    """The answer with the database paths and the corrected numbers blanked."""

    text = json.dumps(body)
    for db_path in db_paths:
        text = text.replace(json.dumps(db_path)[1:-1], "<db>")
    value = json.loads(text)
    if name in UNORDERED:
        value["items"] = sorted(value["items"], key=json.dumps)
    for dotted in CORRECTIONS.get(name, set()):
        value = _corrected(value, dotted.split("."))
    return value


@pytest.mark.parametrize("reference", _reference("api"), ids=lambda p: p.stem)
def test_api_answers_as_v0_2_10(upgraded: tuple[TestClient, str], reference: Path) -> None:
    """Each route answers the upgraded database exactly as v0.2.10 did."""

    expected = json.loads(reference.read_text())
    client, db_path = upgraded
    answer = client.get(expected["path"])
    assert answer.status_code == expected["status"]
    name = reference.stem
    assert _comparable(name, answer.json(), db_path, str(DEFAULT_DB_PATH)) == _comparable(
        name, expected["body"], REFERENCE_DB
    )


@pytest.mark.parametrize("reference", _reference("cli"), ids=lambda p: p.stem)
def test_cli_help_as_v0_2_10(reference: Path, tmp_path: Path) -> None:
    """Every command prints the help v0.2.10 printed."""

    command = [] if reference.stem == "quota-tracker" else reference.stem.split("_")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "PYTHONPATH": str(ROOT),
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
