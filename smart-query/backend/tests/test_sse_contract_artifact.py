"""SSE contract drift tests.

``docs/openapi/sse.json`` is the machine-readable view of the per-turn event
stream consumed by the frontend. It must stay derived from
``app/core/contracts.py`` (names/order/terminal/ping) and cover every field the
payload models require. Change a constant or a model field without updating the
JSON and these tests fail.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from app.core import contracts
from app.schemas import query as schemas

SSE_ARTIFACT = Path(__file__).resolve().parents[2] / "docs" / "openapi" / "sse.json"


@pytest.fixture(scope="module")
def contract() -> dict[str, Any]:
    return json.loads(SSE_ARTIFACT.read_text(encoding="utf-8"))


def _event_models() -> dict[str, type[schemas.TurnEvent]]:
    models: dict[str, type[schemas.TurnEvent]] = {}
    for cls in schemas.TurnEvent.__subclasses__():
        event_name = getattr(cls, "event_name", None)
        if event_name:
            models[event_name] = cls
    return models


def test_event_names_and_order_match_contracts(contract: dict[str, Any]) -> None:
    assert contract["event_order"] == list(contracts.SSE_EVENT_ORDER)
    assert set(contract["terminal_events"]) == contracts.SSE_TERMINAL_EVENTS
    assert contract["ping"]["event"] == contracts.SSE_PING_EVENT
    assert contract["ping"]["has_data"] is False
    assert contract["envelope"]["fields"] == list(contracts.SSE_ENVELOPE_FIELDS)
    assert contract["envelope"]["seq_start"] == contracts.SSE_SEQ_START
    assert contract["disconnect"]["server_marks_turn"] == "cancelled"
    assert contract["disconnect"]["client_may_replay_turn"] is False


def test_schema_event_registry_matches_contracts(contract: dict[str, Any]) -> None:
    """The pydantic registry and contracts.py name the same events, in order."""
    models = _event_models()
    assert set(models) == set(contracts.SSE_EVENT_ORDER)
    assert {name for name, cls in models.items() if cls in schemas.TERMINAL_EVENTS} == set(
        contracts.SSE_TERMINAL_EVENTS
    )
    ordered = sorted(models, key=lambda name: schemas.EVENT_ORDER[models[name]])
    assert ordered == list(contracts.SSE_EVENT_ORDER)
    assert contract["event_order"] == ordered


@pytest.mark.parametrize("event_name", contracts.SSE_EVENT_ORDER)
def test_required_fields_cover_payload_models(event_name: str, contract: dict[str, Any]) -> None:
    model = _event_models()[event_name]
    required = {name for name, field in model.model_fields.items() if field.is_required()}
    declared = set(contract["required_fields"].get(event_name, []))
    assert required <= declared, (
        f"{event_name}: JSON is missing required fields {required - declared}"
    )
    assert declared <= set(model.model_fields), f"{event_name}: JSON names unknown fields"


def test_required_fields_cover_all_events(contract: dict[str, Any]) -> None:
    assert set(contract["required_fields"]) == set(contracts.SSE_EVENT_ORDER)
