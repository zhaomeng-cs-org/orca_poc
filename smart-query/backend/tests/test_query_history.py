"""Query history: server-side scope, keyset paging, filters and redaction."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from app.models.query import QuerySession, QuerySql, QueryTurn
from app.models.rbac import Tenant
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from tests.conftest import auth_header, create_datasource, create_user

SELF_ONLY_EMAIL = "history-self@example.com"
AUDIT_EMAIL = "history-audit@example.com"
PASSWORD = "HistoryPass123!"


async def _tenant_id(app: FastAPI) -> uuid.UUID:
    async with app.state.session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        return tenant.id


async def _new_session(app: FastAPI, tenant_id: uuid.UUID, user_id: uuid.UUID) -> uuid.UUID:
    async with app.state.session_factory() as session:
        row = QuerySession(tenant_id=tenant_id, user_id=user_id, status="active")
        session.add(row)
        await session.commit()
        return row.id


async def _seed_turn(
    app: FastAPI,
    tenant_id: uuid.UUID,
    session_id: uuid.UUID,
    *,
    turn_index: int,
    question: str = "最近7天订单量",
    status: str = "ok",
    created_at: datetime | None = None,
    datasource_id: uuid.UUID | None = None,
    draft_sql: str | None = "SELECT count(*) FROM orders",
    rewritten_sql: str | None = "SELECT count(*) FROM orders LIMIT 200",
    details: dict[str, Any] | None = None,
    role_snapshot: list[Any] | None = None,
) -> uuid.UUID:
    async with app.state.session_factory() as session:
        turn = QueryTurn(
            tenant_id=tenant_id,
            session_id=session_id,
            turn_index=turn_index,
            question=question,
            status="done" if status == "ok" else "error",
            latency_ms=42,
            created_at=created_at or datetime.now(UTC),
        )
        session.add(turn)
        await session.flush()
        session.add(
            QuerySql(
                tenant_id=tenant_id,
                turn_id=turn.id,
                datasource_id=datasource_id,
                draft_sql=draft_sql,
                rewritten_sql=rewritten_sql,
                status=status,
                row_count=3,
                duration_ms=12,
                error_code=None if status == "ok" else "SMQ-DP-005",
                error_message=None if status == "ok" else "failed",
                perm_fp="ff" * 32,
                role_snapshot=role_snapshot or ["analyst"],
                details=details or {},
            )
        )
        await session.commit()
        return turn.id


async def _login_raw(client: AsyncClient, email: str) -> str:
    response = await client.post(
        "/api/v1/admin/auth/login", json={"username": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


async def test_scope_is_forced_server_side(admin_client: AsyncClient, admin_app: FastAPI) -> None:
    tenant_id = await _tenant_id(admin_app)
    suffix = uuid.uuid4().hex[:6]
    self_email = f"self-{suffix}@example.com"
    other_email = f"other-{suffix}@example.com"
    audit_email = f"audit-{suffix}@example.com"
    self_id = await create_user(
        admin_app, email=self_email, password=PASSWORD, permission_codes=["session:read:self"]
    )
    other_id = await create_user(
        admin_app, email=other_email, password=PASSWORD, permission_codes=["session:read:self"]
    )
    await create_user(
        admin_app, email=audit_email, password=PASSWORD, permission_codes=["audit:read"]
    )
    self_token = await _login_raw(admin_client, self_email)
    audit_token = await _login_raw(admin_client, audit_email)

    self_session = await _new_session(admin_app, tenant_id, self_id)
    other_session = await _new_session(admin_app, tenant_id, other_id)
    self_turn = await _seed_turn(admin_app, tenant_id, self_session, turn_index=1, question="mine")
    other_turn = await _seed_turn(
        admin_app, tenant_id, other_session, turn_index=1, question="theirs"
    )

    # Even when asking for another user's rows, a self-only token sees its own.
    response = await admin_client.get(
        "/api/v1/admin/query-history",
        params={"user_id": str(other_id)},
        headers=auth_header(self_token),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["turn_id"] for item in body["items"]] == [str(self_turn)]

    # Detail of another user's turn is 404, not 403 (no existence oracle).
    denied = await admin_client.get(
        f"/api/v1/admin/query-history/{other_turn}", headers=auth_header(self_token)
    )
    assert denied.status_code == 404

    # audit:read sees the whole tenant and can fetch that detail.
    seen = await admin_client.get("/api/v1/admin/query-history", headers=auth_header(audit_token))
    assert seen.status_code == 200, seen.text
    assert {item["turn_id"] for item in seen.json()["items"]} >= {
        str(self_turn),
        str(other_turn),
    }
    narrowed = await admin_client.get(
        "/api/v1/admin/query-history",
        params={"user_id": str(self_id)},
        headers=auth_header(audit_token),
    )
    assert narrowed.status_code == 200, narrowed.text
    assert [item["turn_id"] for item in narrowed.json()["items"]] == [str(self_turn)]
    detail = await admin_client.get(
        f"/api/v1/admin/query-history/{other_turn}", headers=auth_header(audit_token)
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["user_id"] == str(other_id)


async def test_keyset_paging_neither_skips_nor_repeats(
    admin_client: AsyncClient, admin_app: FastAPI
) -> None:
    tenant_id = await _tenant_id(admin_app)
    email = f"pager-{uuid.uuid4().hex[:6]}@example.com"
    user_id = await create_user(
        admin_app, email=email, password=PASSWORD, permission_codes=["session:read:self"]
    )
    token = await _login_raw(admin_client, email)
    session_id = await _new_session(admin_app, tenant_id, user_id)
    same_instant = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    seeded = [
        await _seed_turn(
            admin_app,
            tenant_id,
            session_id,
            turn_index=index + 1,
            question=f"q{index}",
            created_at=same_instant,
        )
        for index in range(5)
    ]

    collected: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params: dict[str, str | int] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        response = await admin_client.get(
            "/api/v1/admin/query-history", params=params, headers=auth_header(token)
        )
        assert response.status_code == 200, response.text
        body = response.json()
        collected.extend(item["turn_id"] for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(collected) == 5
    assert len(set(collected)) == 5
    assert set(collected) == {str(item) for item in seeded}
    assert collected[-1] == str(min(seeded))


async def test_filters_compose(
    admin_client: AsyncClient, admin_app: FastAPI, admin_token: str
) -> None:
    tenant_id = await _tenant_id(admin_app)
    email = f"filter-{uuid.uuid4().hex[:6]}@example.com"
    user_id = await create_user(
        admin_app, email=email, password=PASSWORD, permission_codes=["session:read:self"]
    )
    token = await _login_raw(admin_client, email)
    session_id = await _new_session(admin_app, tenant_id, user_id)
    ds_a = uuid.UUID(str((await create_datasource(admin_client, admin_token))["id"]))
    ds_b = uuid.UUID(str((await create_datasource(admin_client, admin_token))["id"]))
    now = datetime.now(UTC)
    await _seed_turn(
        admin_app,
        tenant_id,
        session_id,
        turn_index=1,
        question="上月订单量",
        status="ok",
        created_at=now - timedelta(hours=3),
        datasource_id=ds_a,
    )
    await _seed_turn(
        admin_app,
        tenant_id,
        session_id,
        turn_index=2,
        question="上月退款量",
        status="blocked",
        created_at=now - timedelta(hours=2),
        datasource_id=ds_b,
    )
    await _seed_turn(
        admin_app,
        tenant_id,
        session_id,
        turn_index=3,
        question="本月订单量",
        status="ok",
        created_at=now - timedelta(hours=1),
        datasource_id=ds_a,
    )

    async def query(**params: Any) -> list[dict[str, Any]]:
        response = await admin_client.get(
            "/api/v1/admin/query-history",
            params=params,
            headers=auth_header(token),
        )
        assert response.status_code == 200, response.text
        return response.json()["items"]

    assert [item["question"] for item in await query(status="blocked")] == ["上月退款量"]
    assert [item["question"] for item in await query(keyword="订单")] == [
        "本月订单量",
        "上月订单量",
    ]
    assert [item["question"] for item in await query(datasource_id=str(ds_a))] == [
        "本月订单量",
        "上月订单量",
    ]
    windowed = await query(
        started_at=(now - timedelta(hours=2, minutes=30)).isoformat(),
        ended_at=(now - timedelta(hours=1, minutes=30)).isoformat(),
    )
    assert [item["question"] for item in windowed] == ["上月退款量"]
    combined = await query(status="ok", datasource_id=str(ds_a), keyword="本月")
    assert [item["question"] for item in combined] == ["本月订单量"]


async def test_detail_is_redacted_and_labels_the_snapshot(
    admin_client: AsyncClient, admin_app: FastAPI
) -> None:
    tenant_id = await _tenant_id(admin_app)
    email = f"redact-{uuid.uuid4().hex[:6]}@example.com"
    user_id = await create_user(
        admin_app, email=email, password=PASSWORD, permission_codes=["session:read:self"]
    )
    token = await _login_raw(admin_client, email)
    session_id = await _new_session(admin_app, tenant_id, user_id)
    secret = "beijing-hq-customer"
    turn_id = await _seed_turn(
        admin_app,
        tenant_id,
        session_id,
        turn_index=1,
        draft_sql=f"SELECT * FROM orders WHERE city = '{secret}'",  # noqa: S608
        rewritten_sql=f"SELECT * FROM orders WHERE city = '{secret}' LIMIT 200",  # noqa: S608
        details={
            "applied_policies": [
                {"type": "row_filter", "detail": {"table": "orders", "bound": True}}
            ],
            "metrics": ["orders_count"],
            "tables": ["orders"],
        },
        role_snapshot=["analyst", "auditor"],
    )

    response = await admin_client.get(
        f"/api/v1/admin/query-history/{turn_id}", headers=auth_header(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert secret not in (body["draft_sql"] or "")
    assert secret not in (body["rewritten_sql"] or "")
    assert "?" in (body["draft_sql"] or "")
    assert body["sql_redacted"] is True
    assert body["metrics"] == ["orders_count"]
    assert body["tables"] == ["orders"]
    assert body["applied_policies"][0]["type"] == "row_filter"
    assert body["role_snapshot"] == ["analyst", "auditor"]
    # The reader is told the snapshot is historical, never current RBAC.
    assert body["role_snapshot_scope"] == "at_turn"
    assert body["perm_fp"] == "ff" * 32


async def test_invalid_cursor_is_422(admin_client: AsyncClient, admin_app: FastAPI) -> None:
    email = f"cursor-{uuid.uuid4().hex[:6]}@example.com"
    await create_user(
        admin_app, email=email, password=PASSWORD, permission_codes=["session:read:self"]
    )
    token = await _login_raw(admin_client, email)
    response = await admin_client.get(
        "/api/v1/admin/query-history",
        params={"cursor": "not-a-token"},
        headers=auth_header(token),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "SMQ-COMMON-422"


async def test_requires_a_read_permission(admin_client: AsyncClient, admin_app: FastAPI) -> None:
    email = f"none-{uuid.uuid4().hex[:6]}@example.com"
    await create_user(admin_app, email=email, password=PASSWORD)
    token = await _login_raw(admin_client, email)
    response = await admin_client.get("/api/v1/admin/query-history", headers=auth_header(token))
    assert response.status_code == 403
