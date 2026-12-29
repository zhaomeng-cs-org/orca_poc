"""Export the two services' OpenAPI schemas as committed artifacts.

Usage (from ``backend/``)::

    uv run python scripts/dump_openapi.py          # rewrite docs/openapi/*.json
    uv run python scripts/dump_openapi.py --check  # fail on drift (CI)

The artefacts are part of the repository contract: ``tests/test_openapi_artifacts.py``
asserts the checked-in JSON equals ``app.openapi()`` so a contract change that
forgets to re-export fails CI.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
OPENAPI_DIR = REPO_DIR / "docs" / "openapi"

# Schema-relevant settings are pinned here so the artefacts do not depend on a
# developer's local .env. Everything else (DB URLs, secrets) never reaches the
# OpenAPI document.
CANONICAL_ENV = {
    "SMQ_APP_NAME": "smart-query",
    "SMQ_ADMIN_ROUTER_PREFIX": "/api/v1/admin",
    "SMQ_QUERY_ROUTER_PREFIX": "/api/v1/query",
    "SMQ_REQUEST_ID_HEADER": "X-Request-ID",
}

ARTIFACTS = ("admin", "query")


def _prepare_import_path() -> None:
    # ``python scripts/dump_openapi.py`` puts scripts/ (not backend/) on
    # sys.path, so app imports would otherwise fail.
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))


def generate() -> dict[str, dict[str, Any]]:
    """Return ``{"admin": schema, "query": schema}`` from the live apps."""
    for key, value in CANONICAL_ENV.items():
        os.environ[key] = value
    _prepare_import_path()

    from app.admin.main import app as admin_app
    from app.query.main import app as query_app

    return {"admin": admin_app.openapi(), "query": query_app.openapi()}


def serialize(schema: dict[str, Any]) -> str:
    """Stable text form: sorted keys, two-space indent, trailing newline."""
    return json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def artifact_path(name: str) -> Path:
    return OPENAPI_DIR / f"{name}.json"


def write_artifacts(schemas: dict[str, dict[str, Any]] | None = None) -> list[Path]:
    schemas = schemas or generate()
    OPENAPI_DIR.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in ARTIFACTS:
        path = artifact_path(name)
        path.write_text(serialize(schemas[name]), encoding="utf-8", newline="\n")
        written.append(path)
    return written


def check_artifacts(schemas: dict[str, dict[str, Any]] | None = None) -> list[str]:
    """Return human-readable drift messages (empty when everything matches)."""
    schemas = schemas or generate()
    problems: list[str] = []
    for name in ARTIFACTS:
        path = artifact_path(name)
        expected = serialize(schemas[name])
        if not path.exists():
            problems.append(f"{path} is missing; run `make openapi`")
            continue
        actual = path.read_text(encoding="utf-8")
        if actual != expected:
            problems.append(f"{path} is stale; run `make openapi`")
    return problems


__all__ = [
    "ARTIFACTS",
    "OPENAPI_DIR",
    "artifact_path",
    "check_artifacts",
    "generate",
    "serialize",
    "write_artifacts",
]
