"""Write the OpenAPI schema of the versioned API to ``docs/api/openapi-v1.json``.

Run it after changing ``quota_tracker/api/v1_models.py`` or the ``/api/v1``
routes; ``tests/integration/test_api_v1.py`` fails while the file is stale.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from quota_tracker.api import create_app
from quota_tracker.api.v1 import openapi_v1

OUT = Path(__file__).resolve().parents[1] / "docs" / "api" / "openapi-v1.json"


def main() -> None:
    """Generate the schema from the app's routes and write it."""

    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(db_path=Path(tmp) / "db.sqlite3", config_path=Path(tmp) / "c.json")
        OUT.write_text(json.dumps(openapi_v1(app), indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
