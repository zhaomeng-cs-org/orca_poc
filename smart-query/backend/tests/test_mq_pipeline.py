"""M3 main-link tests: Tier A production/consumption, poll fallback, Tier B.

All tests are real ASGI + PostgreSQL/Redis integration tests. The broker is a
fake/stub on purpose: real RocketMQ verification is manual and documented in
``docs/mq-mainlink.md`` (not run in CI).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from app.models.outbox import OutboxEvent
from app.models.rbac import Tenant
from app.models.semantic import Release, ReleaseActivation
from app.mq.business_events import (
    ERROR_MESSAGE_MAX_LENGTH,
    build_terminal_events,
)
from app.mq.consumer import IdempotentHandler
from app.mq.dedup import RedisDedupStore
from app.mq.envelope import EventEnvelope
from app.mq.events import (
    AGENT_ACTIVATED,
    AUDIT_ACTIONS,
    OUTBOX_ALLOWED_EVENT_TYPES,
    RELEASE_ACTIVATED,
    SEMANTIC_CHANGED,
    UnknownEventTypeError,
)
from app.outbox.relay import OutboxRelay, RelayConfig
from app.outbox.service import enqueue
from app.query.generators import MockTurnGenerator, TurnContext
from app.query.release_sync import ReleaseSyncService
from app.query.sse import SseTurnStream
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from tests.conftest import REDIS_URL, auth_header, create_datasource
from tests.test_release import _create_release, _valid_model

SECRET_ENV = "SMQ_TEST_SEMANTIC_SECRET"


class _FakeMessage:
    def __init__(self, body: bytes, message_id: str = "mid-1") -> None:
        self.body = body
        self.message_id = message_id
        self.delivery_attempt = 1


async def _tenant(app: FastAPI) -> uuid.UUID:
    """Return the default tenant, creating it when this worker's DB lacks it.

    Only admin-svc seeds on startup; query-svc does not. Under ``pytest -n``
    a worker that receives only query-svc tests therefore has an empty
    ``cp_tenant`` table, so the previous "an earlier test already seeded it"
    assumption made this file order-dependent. Ensure it here instead; the
    insert is idempotent (``cp_tenant.code`` is unique) and matches the
    bootstrap seed's fields.
    """
    factory = app.state.session_factory
    async with factory() as session:
        tenant_id = await session.scalar(select(Tenant.id).where(Tenant.code == "default"))
        if tenant_id is None:
            tenant = Tenant(code="default", name="Default Tenant")
            session.add(tenant)
            try:
                await session.commit()
                tenant_id = tenant.id
            except IntegrityError:
                # Another process seeded it first; re-read instead of failing.
                await session.rollback()
                tenant_id = await session.scalar(select(Tenant.id).where(Tenant.code == "default"))
    assert tenant_id is not None
    return tenant_id


# --------------------------------------------------------------------------
# Tier A production
# --------------------------------------------------------------------------
async def test_release_publish_payload_has_required_fields(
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

    async with admin_app.state.session_factory() as session:
        rows = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == RELEASE_ACTIVATED)
            )
        ).all()
    match = [row for row in rows if row.payload.get("release_id") == release["release_id"]]
    assert len(match) == 1
    row = match[0]
    payload = row.payload
    for key in ("release_id", "tenant_id", "version", "target_summary", "occurred_at"):
        assert key in payload, f"missing {key} in {payload}"
    assert payload["tenant_id"] == str(row.tenant_id)
    assert payload["target_summary"]["target_type"] == "tenant"
    assert datetime.fromisoformat(payload["occurred_at"]).tzinfo is not None


async def test_agent_publish_writes_outbox_in_same_transaction(
    admin_client: AsyncClient, admin_app: FastAPI, admin_token: str
) -> None:
    headers = auth_header(admin_token)
    created = await admin_client.post(
        "/api/v1/admin/agents",
        json={"name": f"agent_{uuid.uuid4().hex[:8]}", "llm_model": "smq/default"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    agent = created.json()

    published = await admin_client.post(
        f"/api/v1/admin/agents/{agent['id']}/publish", headers=headers
    )
    assert published.status_code == 200, published.text

    async with admin_app.state.session_factory() as session:
        rows = (
            await session.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == AGENT_ACTIVATED)
            )
        ).all()
    match = [row for row in rows if row.payload.get("agent_id") == agent["id"]]
    assert len(match) == 1
    assert match[0].payload["version"] == agent["version"]
    assert match[0].payload["occurred_at"]


async def test_agent_activated_outbox_row_is_relayed(
    admin_client: AsyncClient, admin_app: FastAPI, admin_token: str
) -> None:
    """Agent publish/activate is durable and visible to the outbox relay.

    No broker is involved: the relay's sender is a fake, so this proves the
    ``cp_outbox`` row written by the publish transaction is exactly what the
    relay hands to the producer (event id, type and payload).
    """
    headers = auth_header(admin_token)
    created = await admin_client.post(
        "/api/v1/admin/agents",
        json={"name": f"agent_{uuid.uuid4().hex[:8]}", "llm_model": "smq/default"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    agent = created.json()

    published = await admin_client.post(
        f"/api/v1/admin/agents/{agent['id']}/publish", headers=headers
    )
    assert published.status_code == 200, published.text

    async with admin_app.state.session_factory() as session:
        rows = (
            await session.scalars(
                select(OutboxEvent).where(
                    OutboxEvent.event_type == AGENT_ACTIVATED,
                    OutboxEvent.status == "pending",
                )
            )
        ).all()
    match = [row for row in rows if row.payload.get("agent_id") == agent["id"]]
    assert len(match) == 1
    row = match[0]
    assert AGENT_ACTIVATED == "cp.agent.activated"
    assert row.event_type == "cp.agent.activated"
    assert row.payload["version"] == agent["version"]

    delivered: list[EventEnvelope] = []

    def sender(envelope: EventEnvelope) -> str:
        delivered.append(envelope)
        return f"mid-{envelope.event_id}"

    relay = OutboxRelay(
        admin_app.state.session_factory,
        sender,
        config=RelayConfig(batch_size=100, max_attempts=3),
    )
    await relay.run_once()

    envelopes = [envelope for envelope in delivered if envelope.event_id == str(row.event_id)]
    assert len(envelopes) == 1
    envelope = envelopes[0]
    assert envelope.event_type == "cp.agent.activated"
    assert envelope.payload["agent_id"] == agent["id"]
    assert envelope.payload["version"] == agent["version"]

    async with admin_app.state.session_factory() as session:
        reloaded = await session.get(OutboxEvent, row.id)
    assert reloaded is not None and reloaded.status == "sent"


async def test_outbox_rejects_non_allowlisted_event_types(admin_app: FastAPI) -> None:
    tenant_id = await _tenant(admin_app)
    async with admin_app.state.session_factory() as session:
        with pytest.raises(UnknownEventTypeError):
            await enqueue(session, tenant_id=tenant_id, event_type="audit.release.activated")
        await session.rollback()


def test_audit_actions_are_outside_the_outbox_allow_list() -> None:
    assert (
        frozenset({RELEASE_ACTIVATED, AGENT_ACTIVATED, SEMANTIC_CHANGED})
        == OUTBOX_ALLOWED_EVENT_TYPES
    )
    assert OUTBOX_ALLOWED_EVENT_TYPES.isdisjoint(AUDIT_ACTIONS)
    assert not any(action.startswith("audit") for action in OUTBOX_ALLOWED_EVENT_TYPES)


async def test_relay_marks_pending_sent_with_fake_producer(admin_app: FastAPI) -> None:
    tenant_id = await _tenant(admin_app)
    event_id = uuid.uuid4()
    async with admin_app.state.session_factory() as session:
        row = await enqueue(
            session,
            tenant_id=tenant_id,
            event_type=RELEASE_ACTIVATED,
            payload={"relay": "mainlink"},
            event_id=event_id,
        )
        await session.flush()
        outbox_id = row.id
        await session.commit()

    delivered: list[EventEnvelope] = []

    def sender(envelope: EventEnvelope) -> str:
        delivered.append(envelope)
        return f"mid-{envelope.event_id}"

    relay = OutboxRelay(
        admin_app.state.session_factory,
        sender,
        config=RelayConfig(batch_size=100, max_attempts=3),
    )
    result = await relay.run_once()
    assert result.sent >= 1
    assert any(envelope.event_id == str(event_id) for envelope in delivered)

    async with admin_app.state.session_factory() as session:
        row = await session.get(OutboxEvent, outbox_id)
    assert row is not None and row.status == "sent"


# --------------------------------------------------------------------------
# Tier A consumption + poll fallback
# --------------------------------------------------------------------------
async def test_tier_a_consumer_dedupes_same_event_id(query_app: FastAPI) -> None:
    tenant_id = await _tenant(query_app)
    sync = ReleaseSyncService(query_app.state.session_factory)
    dedup = RedisDedupStore(REDIS_URL, key_prefix="smq:test:dedup:")
    handler = IdempotentHandler(sync.handle_event, dedup)

    envelope = EventEnvelope.create(
        tenant_id=str(tenant_id),
        event_type=RELEASE_ACTIVATED,
        payload={
            "tenant_id": str(tenant_id),
            "version": 7,
            "release_id": str(uuid.uuid4()),
        },
        occurred_at=datetime.now(UTC),
    )
    message = _FakeMessage(envelope.body_bytes())
    assert handler.handle(message) is True
    # Same event_id again: the dedupe claim rejects it before the handler.
    assert handler.handle(_FakeMessage(envelope.body_bytes(), "mid-2")) is True

    assert sync.cache.invalidations(tenant_id) == 1
    assert sync.cache.current_version(tenant_id) == 7


async def test_tier_a_consumer_updates_semantic_changed_cache(query_app: FastAPI) -> None:
    tenant_id = await _tenant(query_app)
    sync = ReleaseSyncService(query_app.state.session_factory)
    envelope = EventEnvelope.create(
        tenant_id=str(tenant_id),
        event_type=SEMANTIC_CHANGED,
        payload={"tenant_id": str(tenant_id), "affected_ids": [str(uuid.uuid4())]},
    )
    assert sync.handle_event(envelope) is True
    assert sync.cache.total_invalidations() == 1
    assert sync.cache.current_version(tenant_id) is None


async def test_poll_fallback_detects_db_version_change(query_app: FastAPI) -> None:
    """The poller picks up a DB release-version change without any event.

    Create our own release + current activation at the tenant's next version
    instead of mutating "whatever release an earlier test published". The old
    shape assumed a published release/activation already existed in this
    worker's database, which is false under xdist.
    """
    tenant_id = await _tenant(query_app)
    async with query_app.state.session_factory() as session:
        current = await session.scalar(
            select(func.max(Release.version)).where(Release.tenant_id == tenant_id)
        )
        initial_version = int(current or 0) + 1
        release = Release(
            tenant_id=tenant_id,
            version=initial_version,
            snapshot={},
            snapshot_hash="0" * 64,
            status="published",
            published_at=datetime.now(UTC),
        )
        session.add(release)
        await session.flush()
        session.add(
            ReleaseActivation(
                tenant_id=tenant_id,
                release_id=release.release_id,
                target_type="user",
                target_key=f"poll-{uuid.uuid4()}",
                is_current=True,
                activated_at=datetime.now(UTC),
            )
        )
        await session.commit()
        release_pk = release.id

    sync = ReleaseSyncService(query_app.state.session_factory, poll_interval_seconds=0.02)
    sync.start()
    try:
        deadline = asyncio.get_running_loop().time() + 3.0
        while sync.cache.current_version(tenant_id) != initial_version:
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("poller never observed the initial release version")
            await asyncio.sleep(0.02)

        # Now change the version directly in the database: no event is emitted.
        new_version = initial_version + 1
        async with query_app.state.session_factory() as session:
            release = await session.get(Release, release_pk)
            assert release is not None
            release.version = new_version
            await session.commit()

        deadline = asyncio.get_running_loop().time() + 3.0
        while sync.cache.current_version(tenant_id) != new_version:
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("poller never observed the new release version")
            await asyncio.sleep(0.02)
    finally:
        await sync.stop()

    fragment = sync.healthz_fragment()
    assert fragment["current_version"] == new_version
    assert fragment["last_poll_at"] is not None
    assert fragment["stale_seconds"] is not None


# --------------------------------------------------------------------------
# Tier B production
# --------------------------------------------------------------------------
def _ctx() -> TurnContext:
    return TurnContext(
        session_id=uuid.uuid4(),
        turn_id=uuid.uuid4(),
        release_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        question="q",
        clarification=None,
    )


def test_failed_event_payload_has_no_sql_or_secrets() -> None:
    ctx = _ctx()
    events = build_terminal_events(
        ctx,
        status="error",
        latency_ms=42,
        error_code="SMQ-DP-500",
        error_message="x" * (ERROR_MESSAGE_MAX_LENGTH + 100),
    )
    assert len(events) == 1
    envelope = events[0]
    assert envelope.event_type == "query.failed"
    payload = envelope.payload
    assert "sql" not in payload
    assert "stack" not in payload
    assert "connection_string" not in payload
    assert payload["error_code"] == "SMQ-DP-500"
    assert payload["error_message"] is not None
    assert len(payload["error_message"]) == ERROR_MESSAGE_MAX_LENGTH
    # Envelope invariants
    uuid.UUID(envelope.event_id)
    assert envelope.tenant_id == str(ctx.tenant_id)
    assert envelope.occurred_at.tzinfo is not None
    assert envelope.version


def test_slow_turn_emits_completed_and_slow() -> None:
    events = build_terminal_events(_ctx(), status="done", latency_ms=9000, usage={"tokens": 1})
    types = [event.event_type for event in events]
    assert types == ["query.completed", "query.slow"]
    assert all(event.event_id for event in events)
    assert len({event.event_id for event in events}) == 2


async def test_sse_done_not_blocked_by_failing_publisher() -> None:
    class FakeRequest:
        async def is_disconnected(self) -> bool:
            await asyncio.sleep(0.01)
            return False

    class FakeState:
        async def finish(self, **_: Any) -> None:
            return None

        async def cancel(self, *, event_names: list[str]) -> None:
            return None

    class BrokenPublisher:
        def __init__(self) -> None:
            self.published: list[EventEnvelope] = []

        async def publish(self, envelope: EventEnvelope) -> None:
            self.published.append(envelope)
            raise RuntimeError("broker down")

    publisher = BrokenPublisher()
    stream = SseTurnStream(
        request=FakeRequest(),  # type: ignore[arg-type]
        generator=MockTurnGenerator("normal"),
        context=_ctx(),
        state=FakeState(),
        heartbeat_seconds=5,
        turn_timeout_seconds=5,
        terminal_audit_seconds=0.0,
        event_publisher=publisher,
    )
    frames = [frame async for frame in stream.stream()]
    await asyncio.sleep(0.05)  # let the background publish task run

    assert any(b"event: done" in frame for frame in frames)
    assert [event.event_type for event in publisher.published] == ["query.completed"]


async def test_query_healthz_reports_release_sync(query_client: AsyncClient) -> None:
    response = await query_client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    sync = body["release_sync"]
    assert "current_version" in sync
    assert "last_poll_at" in sync
    assert "stale_seconds" in sync
