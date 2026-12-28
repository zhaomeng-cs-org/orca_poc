"""Read-only audit query filtering and pagination."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.models.query import AuditQueryLog
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select

from tests.conftest import auth_header, create_user


async def test_audit_query_filters_and_pagination(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    limited_token: str,
) -> None:
    headers = auth_header(admin_token)
    me_response = await admin_client.get("/api/v1/admin/auth/me", headers=headers)
    me = me_response.json()
    tenant_id = uuid.UUID(me["tenant"]["id"])
    admin_id = uuid.UUID(me["id"])
    other_id = await create_user(
        admin_app,
        email=f"audit_{uuid.uuid4().hex[:6]}@example.com",
        password="AuditPass123!",
    )
    now = datetime.now(UTC)
    actions = [f"action_{index}" for index in range(4)]
    factory = admin_app.state.session_factory
    async with factory() as session:
        session.add_all(
            [
                AuditQueryLog(
                    tenant_id=tenant_id,
                    user_id=admin_id,
                    action=actions[0],
                    status="success",
                    detail={"sql": "select 1"},
                    occurred_at=now - timedelta(hours=3),
                ),
                AuditQueryLog(
                    tenant_id=tenant_id,
                    user_id=admin_id,
                    action=actions[1],
                    status="failed",
                    detail={"error": "rejected"},
                    occurred_at=now - timedelta(hours=2),
                ),
                AuditQueryLog(
                    tenant_id=tenant_id,
                    user_id=other_id,
                    action=actions[2],
                    status="success",
                    occurred_at=now - timedelta(hours=1),
                ),
                AuditQueryLog(
                    tenant_id=tenant_id,
                    user_id=admin_id,
                    action=actions[3],
                    status="success",
                    occurred_at=now,
                ),
            ]
        )
        await session.commit()

    async with factory() as session:
        before = await session.scalar(select(func.count()).select_from(AuditQueryLog))

    response = await admin_client.get(
        "/api/v1/admin/audit/queries",
        params={"user_id": str(admin_id), "limit": 2, "offset": 0},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 3
    assert [item["action"] for item in body["items"]] == [actions[3], actions[1]]
    assert set(body["items"][0]) == {
        "id",
        "user_id",
        "session_id",
        "turn_id",
        "action",
        "status",
        "resource_type",
        "resource_id",
        "ip_address",
        "user_agent",
        "detail",
        "occurred_at",
    }
    assert body["items"][1]["detail"] == {"error": "rejected"}

    page_two = await admin_client.get(
        "/api/v1/admin/audit/queries",
        params={"user_id": str(admin_id), "limit": 2, "offset": 2},
        headers=headers,
    )
    assert page_two.status_code == 200
    assert [item["action"] for item in page_two.json()["items"]] == [actions[0]]

    failed = await admin_client.get(
        "/api/v1/admin/audit/queries",
        params={"user_id": str(admin_id), "status": "failed"},
        headers=headers,
    )
    assert failed.status_code == 200
    assert failed.json()["total"] == 1
    assert failed.json()["items"][0]["status"] == "failed"

    windowed = await admin_client.get(
        "/api/v1/admin/audit/queries",
        params={
            "started_at": (now - timedelta(hours=2, minutes=30)).isoformat(),
            "ended_at": (now - timedelta(minutes=30)).isoformat(),
        },
        headers=headers,
    )
    assert windowed.status_code == 200
    assert [item["action"] for item in windowed.json()["items"]] == [actions[2], actions[1]]

    async with factory() as session:
        after = await session.scalar(select(func.count()).select_from(AuditQueryLog))
    assert after == before

    denied = await admin_client.get(
        "/api/v1/admin/audit/queries", headers=auth_header(limited_token)
    )
    assert denied.status_code == 403
