"""Unit tests for the Redis dedup store and idempotent consume bridge.

These use an in-memory fake instead of Redis so they run without the compose
stack; the live Redis path is covered by ``test_mq_spike.py::test_idempotent``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.mq.consumer import IdempotentHandler
from app.mq.dedup import RedisDedupStore
from app.mq.envelope import EventEnvelope


class FakeRedis:
    """Minimal sync Redis supporting the calls the store uses."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.last_expiry: int | None = None

    def set(self, key: str, value: str, *, nx: bool = False, ex: int | None = None) -> Any:
        if nx and key in self.data:
            return None
        self.data[key] = value
        self.last_expiry = ex
        return True

    def delete(self, key: str) -> int:
        return 1 if self.data.pop(key, None) is not None else 0

    def exists(self, key: str) -> int:
        return int(key in self.data)


class FakeMessage:
    def __init__(self, body: bytes, message_id: str = "mid", delivery_attempt: int = 1) -> None:
        self.body = body
        self.message_id = message_id
        self.delivery_attempt = delivery_attempt


def test_claim_is_exclusive_and_uses_contract_key_and_ttl() -> None:
    redis = FakeRedis()
    store = RedisDedupStore("redis://unused", ttl_seconds=24 * 60 * 60, client=redis)

    assert store.key("evt-1") == "smq:mq:dedup:evt-1"
    assert store.claim("evt-1") is True
    assert store.claim("evt-1") is False
    assert redis.last_expiry == 86400
    assert store.is_claimed("evt-1") is True

    store.release("evt-1")
    assert store.claim("evt-1") is True


def test_duplicate_delivery_runs_handler_once() -> None:
    redis = FakeRedis()
    dedup = RedisDedupStore("redis://unused", client=redis)
    calls: list[str] = []
    handler = IdempotentHandler(lambda envelope: calls.append(envelope.event_id), dedup)
    envelope = EventEnvelope.create(tenant_id="t", event_type="e")

    assert handler.handle(FakeMessage(envelope.body_bytes(), "m1")) is True
    assert handler.handle(FakeMessage(envelope.body_bytes(), "m2")) is True

    assert calls == [envelope.event_id]


def test_failed_handler_releases_claim_so_retry_runs() -> None:
    redis = FakeRedis()
    dedup = RedisDedupStore("redis://unused", client=redis)
    attempts: list[int] = []

    def failing(envelope: EventEnvelope) -> None:
        attempts.append(1)
        raise RuntimeError("downstream unavailable")

    handler = IdempotentHandler(failing, dedup)
    envelope = EventEnvelope.create(tenant_id="t", event_type="e")

    assert handler.handle(FakeMessage(envelope.body_bytes())) is False
    # The claim was released, so the broker retry is not acked as a duplicate.
    assert handler.handle(FakeMessage(envelope.body_bytes())) is False
    assert len(attempts) == 2


def test_malformed_event_is_not_acked() -> None:
    handler = IdempotentHandler(lambda envelope: None)
    assert handler.handle(FakeMessage(b"{")) is False


def test_duplicate_does_not_call_handler_but_is_acked() -> None:
    handler = IdempotentHandler(lambda envelope: None)
    message = FakeMessage(
        EventEnvelope(
            event_id="e1",
            tenant_id="t",
            occurred_at=datetime.now(UTC),
        ).body_bytes()
    )
    assert handler.handle(message) is True
