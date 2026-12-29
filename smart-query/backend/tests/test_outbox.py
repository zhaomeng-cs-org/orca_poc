"""Tier A outbox, relay, Tier B direct publisher and audit transactionality."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from app.models.outbox import OutboxEvent
from app.models.query import AuditQueryLog
from app.models.rbac import Tenant
from app.mq.envelope import EventEnvelope
from app.mq.publisher import DirectEventPublisher
from app.outbox.relay import OutboxRelay, RelayConfig
from app.outbox.service import RELEASE_PUBLISHED, SEMANTIC_CHANGED, enqueue
from app.services.audit import record_audit
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from tests.conftest import auth_header, create_datasource
from tests.test_release import _create_release, _valid_model

SECRET_ENV = "SMQ_TEST_SEMANTIC_SECRET"


async def _tenant_id(app: FastAPI) -> uuid.UUID:
    async with app.state.session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        return tenant.id


async def test_semantic_mutation_enqueues_same_transaction(
    admin_client: AsyncClient, admin_app: FastAPI, admin_token: str
) -> None:
    headers = auth_header(admin_token)
    datasource = await create_datasource(admin_client, admin_token)
    response = await admin_client.post(
        "/api/v1/admin/semantic-models",
        json={
            "name": f"outbox_model_{uuid.uuid4().hex[:8]}",
            "datasource_id": str(datasource["id"]),
            "dialect": "pg",
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    model_id = response.json()["id"]

    updated = await admin_client.patch(
        f"/api/v1/admin/semantic-models/{model_id}",
        json={"description": "outbox tracking"},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text

    async with admin_app.state.session_factory() as session:
        rows = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == SEMANTIC_CHANGED)
            )
        ).all()
    match = [
        row
        for row in rows
        if row.payload.get("model_id") == model_id and row.payload.get("action") == "updated"
    ]
    assert match, "semantic update did not enqueue cp.semantic.changed"
    assert match[0].tenant_id is not None


async def test_publish_writes_outbox_and_audit(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SECRET_ENV, json.dumps({"username": "smq", "password": "smq"}))
    headers = auth_header(admin_token)
    datasource = await create_datasource(admin_client, admin_token)
    model, _ = await _valid_model(admin_client, headers, str(datasource["id"]))
    release = await _create_release(admin_client, headers, [model["id"]])

    published = await admin_client.post(
        f"/api/v1/admin/releases/{release['id']}/publish", json={}, headers=headers
    )
    assert published.status_code == 200, published.text
    release_id = release["release_id"]

    async with admin_app.state.session_factory() as session:
        events = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == RELEASE_PUBLISHED)
            )
        ).all()
        audits = (
            await session.scalars(
                select(AuditQueryLog).where(
                    AuditQueryLog.action == "release.activated",
                    AuditQueryLog.resource_id == release_id,
                )
            )
        ).all()

    match = [row for row in events if row.payload.get("release_id") == release_id]
    assert len(match) == 1
    assert match[0].status == "pending"
    assert match[0].payload["target_type"] == "tenant"
    assert len(audits) == 1
    assert audits[0].detail["activation_id"]


async def test_audit_and_outbox_roll_back_with_business_transaction(
    admin_app: FastAPI,
) -> None:
    tenant_id = await _tenant_id(admin_app)
    action = f"test.rollback.{uuid.uuid4().hex[:8]}"
    event_id = uuid.uuid4()

    async with admin_app.state.session_factory() as session:
        record_audit(
            session,
            tenant_id=tenant_id,
            action=action,
            status="denied",
            detail={"case": "rollback"},
        )
        await enqueue(
            session,
            tenant_id=tenant_id,
            event_type=RELEASE_PUBLISHED,
            payload={"case": "rollback"},
            event_id=event_id,
        )
        await session.flush()
        assert await session.scalar(select(AuditQueryLog).where(AuditQueryLog.action == action))
        await session.rollback()

    async with admin_app.state.session_factory() as session:
        assert (
            await session.scalar(select(AuditQueryLog).where(AuditQueryLog.action == action))
        ) is None
        assert (
            await session.scalar(select(OutboxEvent).where(OutboxEvent.event_id == event_id))
        ) is None


async def test_relay_marks_sent_only_after_sender_ack(admin_app: FastAPI) -> None:
    tenant_id = await _tenant_id(admin_app)
    event_id = uuid.uuid4()
    async with admin_app.state.session_factory() as session:
        row = await enqueue(
            session,
            tenant_id=tenant_id,
            event_type=RELEASE_PUBLISHED,
            payload={"relay": "ok"},
            event_id=event_id,
        )
        await session.flush()
        outbox_id = row.id
        await session.commit()

    delivered: list[str] = []

    def sender(envelope: EventEnvelope) -> str:
        delivered.append(envelope.event_id)
        return f"mid-{envelope.event_id}"

    relay = OutboxRelay(
        admin_app.state.session_factory,
        sender,
        config=RelayConfig(batch_size=100, max_attempts=3),
    )
    result = await relay.run_once()
    assert result.sent >= 1
    assert str(event_id) in delivered

    async with admin_app.state.session_factory() as session:
        row = await session.get(OutboxEvent, outbox_id)
        assert row is not None
        assert row.status == "sent"
        assert row.sent_at is not None
        assert row.attempts == 0

    delivered.clear()
    await relay.run_once()
    assert str(event_id) not in delivered, "a sent row must not be relayed twice"


async def test_relay_keeps_failed_row_pending_then_fails_at_limit(admin_app: FastAPI) -> None:
    tenant_id = await _tenant_id(admin_app)
    event_id = uuid.uuid4()
    async with admin_app.state.session_factory() as session:
        row = await enqueue(
            session,
            tenant_id=tenant_id,
            event_type=RELEASE_PUBLISHED,
            payload={"relay": "fail"},
            event_id=event_id,
        )
        await session.flush()
        outbox_id = row.id
        await session.commit()

    def broken_sender(envelope: EventEnvelope) -> str:
        raise RuntimeError("proxy down")

    relay = OutboxRelay(
        admin_app.state.session_factory,
        broken_sender,
        config=RelayConfig(
            batch_size=100,
            max_attempts=2,
            base_backoff_seconds=0.0,
            max_backoff_seconds=0.0,
        ),
        now=lambda: datetime.now(UTC),
    )
    first = await relay.run_once()
    assert first.retried >= 1
    async with admin_app.state.session_factory() as session:
        row = await session.get(OutboxEvent, outbox_id)
        assert row is not None
        assert row.status == "pending"
        assert row.attempts == 1
        assert row.last_error and "proxy down" in row.last_error

    await relay.run_once()
    async with admin_app.state.session_factory() as session:
        row = await session.get(OutboxEvent, outbox_id)
        assert row is not None
        assert row.status == "failed"
        assert row.attempts == 2
    assert relay.counters.get("mq_outbox_failed_total") >= 1
    assert relay.counters.get("mq_outbox_send_failed_total") >= 2


async def test_direct_publisher_retries_three_times_then_counts_drop() -> None:
    envelope = EventEnvelope.create(
        tenant_id=str(uuid.uuid4()), event_type="query.completed", payload={"k": "v"}
    )
    attempts: list[str] = []

    def broken(envelope: EventEnvelope) -> str:
        attempts.append(envelope.event_id)
        raise RuntimeError("nope")

    sleeps: list[float] = []

    async def sleeper(delay: float) -> None:
        sleeps.append(delay)

    publisher = DirectEventPublisher(broken, sleeper=sleeper)
    assert await publisher.publish(envelope) is False
    assert len(attempts) == 3
    assert sleeps == [0.2, 0.4]
    assert publisher.counters.get('mq_send_dropped_total{event_type="query.completed"}') == 1


async def test_direct_publisher_succeeds_without_retry() -> None:
    envelope = EventEnvelope.create(
        tenant_id=str(uuid.uuid4()), event_type="query.slow", payload={}
    )
    calls: list[str] = []

    def sender(envelope: EventEnvelope) -> str:
        calls.append(envelope.event_id)
        return "mid"

    async def sleeper(delay: float) -> None:  # pragma: no cover - must not sleep
        raise AssertionError("should not sleep after a successful send")

    publisher = DirectEventPublisher(sender, sleeper=sleeper)
    assert await publisher.publish(envelope) is True
    assert calls == [envelope.event_id]
    assert publisher.counters.get('mq_send_dropped_total{event_type="query.slow"}') == 0
