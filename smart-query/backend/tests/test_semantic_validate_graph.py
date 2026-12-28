"""Validate gate rules (1, 3, 4 plus dialect) and metric lineage graph."""

from __future__ import annotations

import uuid
from typing import Any

from app.models.rbac import User
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from tests.conftest import ADMIN_EMAIL, auth_header


async def _model(
    client: AsyncClient,
    headers: dict[str, str],
    datasource_id: object,
    *,
    dialect: str = "pg",
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/admin/semantic-models",
        json={
            "name": f"val_{uuid.uuid4().hex[:8]}",
            "datasource_id": str(datasource_id),
            "dialect": dialect,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _table(
    client: AsyncClient, headers: dict[str, str], model_id: str, name: str, visible: bool = True
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/admin/semantic-models/{model_id}/tables",
        json={"table_name": name, "business_name": name, "is_visible": visible},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _column(
    client: AsyncClient,
    headers: dict[str, str],
    table_id: str,
    name: str,
    *,
    pii_level: str = "L0",
    mask_rule: str | None = None,
    semantic_type: str = "dimension",
) -> dict[str, Any]:
    response = await client.post(
        f"/api/v1/admin/tables/{table_id}/columns",
        json={
            "column_name": name,
            "data_type": "bigint",
            "business_name": name,
            "pii_level": pii_level,
            "mask_rule": mask_rule,
            "semantic_type": semantic_type,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _admin_id(app: FastAPI) -> str:
    factory = app.state.session_factory
    async with factory() as session:
        user = await session.scalar(select(User).where(User.username == ADMIN_EMAIL))
        assert user is not None
        return str(user.id)


async def test_validate_gate_errors(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    owner_id = await _admin_id(admin_app)
    model = await _model(admin_client, headers, semantic_datasource["id"])
    orders = await _table(admin_client, headers, model["id"], "orders")
    amount = await _column(admin_client, headers, orders["id"], "amount", semantic_type="measure")
    await _column(
        admin_client,
        headers,
        orders["id"],
        "customer_email",
        pii_level="L2",
        semantic_type="text",
    )
    hidden = await _table(admin_client, headers, model["id"], "secret_facts", visible=False)
    await _column(admin_client, headers, hidden["id"], "secret_value")

    metric = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model['id']}/metrics",
        json={
            "code": "bad_metric",
            "name": "bad",
            "expression_sql": "orders.amount + secret_facts.secret_value + orders.nope",
            "time_column": "orders.missing_time",
            "dimensions": [{"column_id": amount["id"]}],
        },
        headers=headers,
    )
    assert metric.status_code == 201, metric.text

    validated = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model['id']}/validate", headers=headers
    )
    assert validated.status_code == 200, validated.text
    errors = validated.json()["errors"]
    codes = {item["code"] for item in errors}
    assert "pii_mask_required" in codes
    assert "metric_owner_required" in codes
    assert "metric_calibre_required" in codes
    assert "expression_column_missing" in codes
    assert "expression_table_invisible" in codes
    assert "time_column_missing" in codes
    assert "metric_owner_required" in codes
    # Paths are stable and machine-readable.
    assert all({"code", "path", "message", "severity"} == set(item) for item in errors)

    # Fix the gate violations: owner/calibre, mask rule, valid expression.
    fixed = await admin_client.patch(
        f"/api/v1/admin/metrics/{metric.json()['id']}",
        json={
            "expression_sql": "orders.amount",
            "time_column": "orders.amount",
            "owner_id": owner_id,
            "calibre_note": "only paid orders",
        },
        headers=headers,
    )
    assert fixed.status_code == 200, fixed.text
    columns = await admin_client.get(
        f"/api/v1/admin/tables/{orders['id']}/columns", headers=headers
    )
    email_column = next(
        item for item in columns.json()["items"] if item["column_name"] == "customer_email"
    )
    masked = await admin_client.patch(
        f"/api/v1/admin/columns/{email_column['id']}",
        json={"mask_rule": "email_mask"},
        headers=headers,
    )
    assert masked.status_code == 200
    clean = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model['id']}/validate", headers=headers
    )
    assert clean.json()["errors"] == []


async def test_validate_dialect_mismatch(
    admin_client: AsyncClient, admin_token: str, semantic_datasource: dict[str, object]
) -> None:
    headers = auth_header(admin_token)
    model = await _model(admin_client, headers, semantic_datasource["id"], dialect="doris")
    validated = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model['id']}/validate", headers=headers
    )
    assert validated.status_code == 200
    assert "dialect_mismatch" in {item["code"] for item in validated.json()["errors"]}


async def test_graph_metric_to_table_to_column(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    semantic_datasource: dict[str, object],
) -> None:
    headers = auth_header(admin_token)
    owner_id = await _admin_id(admin_app)
    model = await _model(admin_client, headers, semantic_datasource["id"])
    orders = await _table(admin_client, headers, model["id"], "orders")
    amount = await _column(admin_client, headers, orders["id"], "amount", semantic_type="measure")
    region = await _column(admin_client, headers, orders["id"], "region")
    metric = await admin_client.post(
        f"/api/v1/admin/semantic-models/{model['id']}/metrics",
        json={
            "code": "gmv",
            "name": "GMV",
            "expression_sql": "orders.amount",
            "owner_id": owner_id,
            "calibre_note": "paid",
            "dimensions": [{"column_id": region["id"], "is_default": True}],
        },
        headers=headers,
    )
    assert metric.status_code == 201, metric.text

    graph = await admin_client.get(
        f"/api/v1/admin/semantic-models/{model['id']}/graph", headers=headers
    )
    assert graph.status_code == 200, graph.text
    body = graph.json()
    assert body["model"]["id"] == model["id"]
    assert body["tables"][0]["table_name"] == "orders"
    assert body["lineage"] == []
    gmv = body["metrics"][0]
    assert gmv["code"] == "gmv"
    assert gmv["expression_refs"] == ["orders.amount"]
    assert gmv["tables"][0]["table_id"] == orders["id"]
    assert set(gmv["tables"][0]["columns"]) >= {amount["id"], region["id"]}
