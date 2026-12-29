"""The checked-in OpenAPI artefacts must equal the live app schemas.

A backend contract change (route, field, error shape) that forgets to run
``make openapi`` turns these tests red, keeping ``docs/openapi/*.json`` — and
the frontend types generated from them — in sync with the code.
"""

from __future__ import annotations

import pytest

from scripts.openapi_export import (
    ARTIFACTS,
    artifact_path,
    check_artifacts,
    generate,
    serialize,
)


@pytest.fixture(scope="module")
def schemas() -> dict[str, dict[str, object]]:
    return generate()


@pytest.mark.parametrize("name", ARTIFACTS)
def test_artifact_matches_live_schema(
    name: str, schemas: dict[str, dict[str, object]]
) -> None:
    path = artifact_path(name)
    assert path.exists(), f"{path} is missing; run `make openapi`"
    assert path.read_text(encoding="utf-8") == serialize(schemas[name]), (
        f"docs/openapi/{name}.json is stale; run `make openapi`"
    )


def test_export_is_deterministic(schemas: dict[str, dict[str, object]]) -> None:
    """The same app must serialise byte-identically across calls."""
    assert serialize(generate()["admin"]) == serialize(schemas["admin"])
    assert serialize(generate()["query"]) == serialize(schemas["query"])


def test_check_reports_no_drift(schemas: dict[str, dict[str, object]]) -> None:
    assert check_artifacts(schemas) == []
