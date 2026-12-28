"""Semantic CRUD, RBAC and uniqueness mapping."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient

from tests.conftest import auth_header, create_user, login


async def _model(
    client: AsyncClient, headers: dict[str, str], datasource_id: object, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": f"model_{uuid.uuid4().hex[:8]}",
        "description": "sales model",
        "datasource_id": str(datasource_id),
        "dialect": "pg",
        "schema_name": "public",
    }
    payload.update(overrides)
    response = await client.post("/api/v1/admin/semantic-models", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _table(
    client: AsyncClient, headers: dict[str, str], model_id: str, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "table_name": f"orders_{uuid.uuid4().hex[:6]}",
        "business_name": "订单",
        "comment": "order facts",
        "grain": "order_id",
        "pk_columns": ["order_id"],
    }
    payload.update(overrides)
    response = await client.post(
        f"/api/v1/admin/semantic-models/{model_id}/tables", json=payload, headers=headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def _column(
    client: AsyncClient, headers: dict[str, str], table_id: str, **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "column_name": f"col_{uuid.uuid4().hex[:6]}",
        "data_type": "bigint",
        "business_name": "列",
        "semantic_type": "dimension",
    }
    payload.update(overrides)
    response = await client.post(
        f"/api/v1/admin/tables/{table_id}/columns", json=payload, headers=headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def test_semantic_requires_auth_and_permissions(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    limited_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    assert (await admin_client.get("/api/v1/admin/semantic-models")).status_code == 401
    assert (
        await admin_client.get("/api/v1/admin/semantic-models", headers=auth_header(limited_token))
    ).status_code == 403

    read_email = f"semread_{uuid.uuid4().hex[:6]}@example.com"
    await create_user(
        admin_app, email=read_email, password="ReaderPass123!", permission_codes=["semantic:read"]
    )
    read_token = await login(admin_client, read_email, "ReaderPass123!")
    listed = await admin_client.get(
        "/api/v1/admin/semantic-models", headers=auth_header(read_token)
    )
    assert listed.status_code == 200
    denied = await admin_client.post(
        "/api/v1/admin/semantic-models",
        json={
            "name": "nope",
            "datasource_id": semantic_datasource["id"],
            "dialect": "pg",
        },
        headers=auth_header(read_token),
    )
    assert denied.status_code == 403


async def test_semantic_crud_lifecycle(
    admin_client: AsyncClient, admin_token: str, semantic_datasource: dict[str, object]
) -> None:
    headers = auth_header(admin_token)
    model = await _model(admin_client, headers, semantic_datasource["id"])
    model_id = model["id"]

    duplicate = await admin_client.post(
        "/api/v1/admin/semantic-models",
        json={
            "name": model["name"],
            "datasource_id": semantic_datasource["id"],
            "dialect": "pg",
        },
        headers=headers,
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "SMQ-SEM-002"

    listed = await admin_client.get(
        "/api/v1/admin/semantic-models",
        params={"name": model["name"], "limit": 10},
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    table = await _table(admin_client, headers, model_id, table_name="orders_main")
    table_id = table["id"]
    duplicate_table = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/tables",
        json={"table_name": "orders_main", "business_name": "dup"},
        headers=headers,
    )
    assert duplicate_table.status_code == 409
    assert duplicate_table.json()["error"]["code"] == "SMQ-SEM-002"

    order_id = await _column(
        admin_client,
        headers,
        table_id,
        column_name="order_id",
        semantic_type="id",
        pii_level="L0",
    )
    amount = await _column(
        admin_client,
        headers,
        table_id,
        column_name="amount",
        semantic_type="measure",
    )
    duplicate_column = await admin_client.post(
        f"/api/v1/admin/tables/{table_id}/columns",
        json={"column_name": "order_id", "data_type": "bigint", "business_name": "dup"},
        headers=headers,
    )
    assert duplicate_column.status_code == 409

    metric_response = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model_id}/metrics",
        json={
            "code": f"gmv_{uuid.uuid4().hex[:6]}",
            "name": "成交额",
            "expression_sql": f"{table['table_name']}.amount",
            "aggregation": "sum",
            "time_column": f"{table['table_name']}.order_id",
            "format": {"unit": "CNY", "decimals": 2},
            "synonyms": ["销售额"],
            "calibre_note": "paid only",
            "dimensions": [{"column_id": amount["id"], "is_default": True}],
        },
        headers=headers,
    )
    assert metric_response.status_code == 201, metric_response.text
    metric = metric_response.json()
    assert metric["format"] == {"unit": "CNY", "decimals": 2}
    assert metric["dimensions"] == [{"column_id": amount["id"], "is_default": True}]

    patched = await admin_client.patch(
        f"/api/v1/admin/metrics/{metric['id']}",
        json={"name": "GMV", "dimensions": [{"column_id": order_id["id"]}]},
        headers=headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "GMV"
    assert patched.json()["dimensions"][0]["column_id"] == order_id["id"]

    synonym = await admin_client.post(
        f"/api/v1/admin/metrics/{metric['id']}/synonyms",
        json={"term": "成交金额", "weight": 1.5},
        headers=headers,
    )
    assert synonym.status_code == 201, synonym.text
    synonym_id = synonym.json()["id"]
    synonyms = await admin_client.get(
        f"/api/v1/admin/metrics/{metric['id']}/synonyms", headers=headers
    )
    assert synonyms.status_code == 200
    assert synonyms.json()["total"] == 1
    updated = await admin_client.patch(
        f"/api/v1/admin/metrics/{metric['id']}/synonyms/{synonym_id}",
        json={"weight": 2.0},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["weight"] == 2.0
    assert (
        await admin_client.delete(
            f"/api/v1/admin/metrics/{metric['id']}/synonyms/{synonym_id}", headers=headers
        )
    ).status_code == 204

    other = await _table(admin_client, headers, model_id, table_name="customers")
    assert (
        await admin_client.delete(f"/api/v1/admin/tables/{other['id']}", headers=headers)
    ).status_code == 204
    assert (
        await admin_client.delete(f"/api/v1/admin/semantic-models/{model_id}", headers=headers)
    ).status_code == 204
    gone = await admin_client.get(f"/api/v1/admin/semantic-models/{model_id}", headers=headers)
    assert gone.status_code == 404
    assert gone.json()["error"]["code"] == "SMQ-SEM-001"


async def test_publish_and_approve_permissions(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    semantic_datasource: dict[str, object],
) -> None:
    suffix = uuid.uuid4().hex[:6]
    email = f"semwriter_{suffix}@example.com"
    await create_user(
        admin_app,
        email=email,
        password="WriterPass123!",
        permission_codes=["semantic:read", "semantic:write", "metric:read", "metric:write"],
    )
    writer_headers = auth_header(await login(admin_client, email, "WriterPass123!"))
    model = await _model(admin_client, writer_headers, semantic_datasource["id"])

    publish = await admin_client.patch(
        f"/api/v1/admin/semantic-models/{model['id']}",
        json={"status": "active"},
        headers=writer_headers,
    )
    assert publish.status_code == 403
    assert publish.json()["error"]["details"]["required_permission"] == "semantic:publish"

    table = await _table(admin_client, writer_headers, model["id"], table_name="t1")
    column = await _column(admin_client, writer_headers, table["id"], column_name="c1")
    metric_response = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model['id']}/metrics",
        json={
            "code": f"m_{suffix}",
            "name": "metric",
            "expression_sql": "t1.c1",
            "dimensions": [{"column_id": column["id"]}],
        },
        headers=writer_headers,
    )
    assert metric_response.status_code == 201, metric_response.text
    approve = await admin_client.patch(
        f"/api/v1/admin/metrics/{metric_response.json()['id']}",
        json={"status": "approved"},
        headers=writer_headers,
    )
    assert approve.status_code == 403
    assert approve.json()["error"]["details"]["required_permission"] == "metric:approve"
