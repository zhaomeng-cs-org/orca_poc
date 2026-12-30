"""``/healthz.outbox``: pending backlog and the >2 minute stuck counter."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.models.outbox import OutboxEvent
from app.models.rbac import Tenant
from app.outbox.metrics import outbox_health
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select


async def _tenant_id(app: FastAPI) -> uuid.UUID:
    async with app.state.session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        return tenant.id


async def _insert_pending(app: FastAPI, *, count: int, age_minutes: int) -> None:
    tenant_id = await _tenant_id(app)
    created_at = datetime.now(UTC) - timedelta(minutes=age_minutes)
    async with app.state.session_factory() as session:
        for _ in range(count):
            session.add(
                OutboxEvent(
                    tenant_id=tenant_id,
                    event_id=uuid.uuid4(),
                    event_type="test.export.health",
                    payload={},
                    status="pending",
                    created_at=created_at,
                    updated_at=created_at,
                )
            )
        await session.commit()


async def test_outbox_health_counts_pending_and_stuck_over_two_minutes(
    query_app: FastAPI, admin_app: FastAPI
) -> None:
    before = await outbox_health(query_app.state.session_factory)
    await _insert_pending(admin_app, count=3, age_minutes=5)
    await _insert_pending(admin_app, count=2, age_minutes=0)
    after = await outbox_health(query_app.state.session_factory, alert_threshold=100)

    assert after["pending_total"] == before["pending_total"] + 5
    assert after["pending_stuck_over_2m"] == before["pending_stuck_over_2m"] + 3
    assert after["alert_threshold"] == 100
    assert after["degraded"] is (after["pending_stuck_over_2m"] > 100)


async def test_outbox_health_degrades_but_healthz_stays_200(
    query_app: FastAPI, admin_app: FastAPI, query_client: AsyncClient
) -> None:
    # Exceed the threshold regardless of leftovers from other tests.
    before = await outbox_health(query_app.state.session_factory)
    needed = max(0, 101 - before["pending_stuck_over_2m"])
    await _insert_pending(admin_app, count=needed, age_minutes=10)

    response = await query_client.get("/healthz")
    assert response.status_code == 200, response.text
    body = response.json()
    outbox = body["outbox"]
    assert outbox["pending_stuck_over_2m"] > 100
    assert outbox["alert_threshold"] == 100
    assert outbox["degraded"] is True
    # The rest of the probe is unaffected.
    assert body["checks"]["database"] == "ok"
    assert body["service"] == "query-svc"


async def test_admin_healthz_has_the_same_outbox_fragment(admin_client: AsyncClient) -> None:
    response = await admin_client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "admin-svc"
    assert set(body["outbox"]) >= {
        "pending_total",
        "pending_stuck_over_2m",
        "alert_threshold",
        "degraded",
    }


async def test_outbox_health_query_failure_is_an_error_field(
    query_app: FastAPI, query_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenFactory:
        def __call__(self) -> None:
            raise RuntimeError("outbox query exploded")

    broken = BrokenFactory()
    monkeypatch.setattr(query_app.state, "session_factory", broken, raising=False)
    response = await query_client.get("/healthz")
    assert response.status_code == 200, response.text
    body = response.json()
    assert "error" in body["outbox"]
    assert "pending_total" not in body["outbox"]
    assert body["checks"]["database"] == "ok"
