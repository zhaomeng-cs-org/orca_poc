"""Unit tests for the RocketMQ event envelope (no broker required)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from app.mq.envelope import EventEnvelope, InvalidEnvelopeError


def test_envelope_roundtrip_preserves_metadata() -> None:
    occurred_at = datetime(2026, 12, 29, 8, 30, tzinfo=UTC)
    envelope = EventEnvelope.create(
        tenant_id="tenant-a",
        event_type="query.completed",
        occurred_at=occurred_at,
        payload={"query_id": "q-1", "rows": 3},
    )

    restored = EventEnvelope.from_body(envelope.body_bytes())

    assert restored.event_id == envelope.event_id
    assert restored.tenant_id == "tenant-a"
    assert restored.event_type == "query.completed"
    assert restored.version == "1"
    assert restored.occurred_at == occurred_at
    assert restored.payload == {"query_id": "q-1", "rows": 3}


def test_envelope_properties_carry_the_four_required_fields() -> None:
    envelope = EventEnvelope.create(tenant_id="t1", event_type="e", version="2")

    assert envelope.properties() == {
        "event_id": envelope.event_id,
        "tenant_id": "t1",
        "occurred_at": envelope.occurred_at.isoformat(),
        "version": "2",
    }


def test_envelope_rejects_naive_time_and_empty_fields() -> None:
    with pytest.raises(InvalidEnvelopeError):
        EventEnvelope(
            event_id="id",
            tenant_id="t",
            occurred_at=datetime(2026, 1, 1),
        )
    with pytest.raises(InvalidEnvelopeError):
        EventEnvelope(event_id="", tenant_id="t", occurred_at=datetime.now(UTC))


def test_envelope_rejects_invalid_body() -> None:
    with pytest.raises(InvalidEnvelopeError):
        EventEnvelope.from_body(b"not json")
    with pytest.raises(InvalidEnvelopeError):
        EventEnvelope.from_body(b'{"event_id": "only-one-field"}')


def test_envelope_marks_missing_version_invalid() -> None:
    with pytest.raises(InvalidEnvelopeError):
        EventEnvelope.from_mapping(
            {
                "event_id": "id",
                "tenant_id": "t",
                "occurred_at": datetime.now(UTC).isoformat(),
                "version": " ",
            }
        )
