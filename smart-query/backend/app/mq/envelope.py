"""Versioned event envelope carried over RocketMQ.

Every event on the bus carries the four fields the architecture agreed on:
``event_id`` (idempotency key), ``tenant_id`` (isolation), ``occurred_at``
(business time) and ``version`` (schema version). They are written both as
RocketMQ user properties (so they can be filtered/queried without decoding the
body) and into the JSON body (so consumers do not need MQ-specific accessors).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

PROP_EVENT_ID = "event_id"
PROP_TENANT_ID = "tenant_id"
PROP_OCCURRED_AT = "occurred_at"
PROP_VERSION = "version"

_CURRENT_VERSION = "1"


class InvalidEnvelopeError(ValueError):
    """Raised when an envelope is missing a required field."""


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    """A bus event with the mandatory M3 metadata."""

    event_id: str
    tenant_id: str
    occurred_at: datetime
    version: str = _CURRENT_VERSION
    event_type: str = "unknown"
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("event_id", "tenant_id", "version", "event_type"):
            if not str(getattr(self, name)).strip():
                raise InvalidEnvelopeError(f"{name} must not be empty")
        if self.occurred_at.tzinfo is None:
            raise InvalidEnvelopeError("occurred_at must be timezone-aware")

    @classmethod
    def create(
        cls,
        *,
        tenant_id: str,
        event_type: str,
        occurred_at: datetime | None = None,
        version: str = _CURRENT_VERSION,
        payload: Mapping[str, Any] | None = None,
        event_id: str | None = None,
    ) -> EventEnvelope:
        """Create a new envelope with a fresh UUID unless one is supplied."""
        return cls(
            event_id=event_id or str(uuid.uuid4()),
            tenant_id=tenant_id,
            occurred_at=occurred_at or datetime.now(UTC),
            version=version,
            event_type=event_type,
            payload=dict(payload or {}),
        )

    def properties(self) -> dict[str, str]:
        """RocketMQ user properties for this envelope."""
        return {
            PROP_EVENT_ID: self.event_id,
            PROP_TENANT_ID: self.tenant_id,
            PROP_OCCURRED_AT: self.occurred_at.astimezone(UTC).isoformat(),
            PROP_VERSION: self.version,
        }

    def body_bytes(self) -> bytes:
        """JSON body; metadata is duplicated here for transport independence."""
        document = {
            PROP_EVENT_ID: self.event_id,
            PROP_TENANT_ID: self.tenant_id,
            PROP_OCCURRED_AT: self.occurred_at.astimezone(UTC).isoformat(),
            PROP_VERSION: self.version,
            "event_type": self.event_type,
            "payload": dict(self.payload),
        }
        return json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()

    @classmethod
    def from_mapping(cls, document: Mapping[str, Any]) -> EventEnvelope:
        """Rebuild an envelope from a decoded JSON body."""
        try:
            occurred_at = datetime.fromisoformat(str(document[PROP_OCCURRED_AT]))
        except (KeyError, ValueError) as exc:
            raise InvalidEnvelopeError("occurred_at is missing or invalid") from exc
        return cls(
            event_id=str(document[PROP_EVENT_ID]),
            tenant_id=str(document[PROP_TENANT_ID]),
            occurred_at=occurred_at,
            version=str(document[PROP_VERSION]),
            event_type=str(document.get("event_type", "unknown")),
            payload=dict(document.get("payload") or {}),
        )

    @classmethod
    def from_body(cls, body: bytes | str) -> EventEnvelope:
        """Rebuild an envelope from raw message bytes."""
        raw = body.decode() if isinstance(body, bytes) else body
        try:
            document = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise InvalidEnvelopeError("event body is not valid JSON") from exc
        if not isinstance(document, Mapping):
            raise InvalidEnvelopeError("event body must be a JSON object")
        return cls.from_mapping(document)
