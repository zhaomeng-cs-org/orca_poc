"""Quota policy CRUD and effective-limit priority."""

from __future__ import annotations

import uuid

from fastapi import FastAPI
from httpx import AsyncClient

from tests.conftest import auth_header, create_user


async def _tenant_id(client: AsyncClient, headers: dict[str, str]) -> str:
    response = await client.get("/api/v1/admin/auth/me", headers=headers)
    assert response.status_code == 200
    body = response.json()
    tenant_id = body["tenant"]["id"]
    assert isinstance(tenant_id, str)
    return tenant_id


async def _policy(
    client: AsyncClient, headers: dict[str, str], **payload: object
) -> dict[str, object]:
    response = await client.post("/api/v1/admin/quota-policies", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def test_quota_crud_and_effective_priority(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    limited_token: str,
) -> None:
    headers = auth_header(admin_token)
    tenant_id = await _tenant_id(admin_client, headers)
    email = f"quota_{uuid.uuid4().hex[:6]}@example.com"
    user_id = str(
        await create_user(
            admin_app,
            email=email,
            password="QuotaPass123!",
            permission_codes=["role:read"],
        )
    )
    role_code = f"role_{email.split('@')[0]}"

    tenant_policy = await _policy(
        admin_client,
        headers,
        subject_type="tenant",
        subject_key=tenant_id,
        period="month",
        max_queries=100,
        max_rows=1000,
    )
    role_policy = await _policy(
        admin_client,
        headers,
        subject_type="role",
        subject_key=role_code,
        period="month",
        max_queries=50,
        max_llm_tokens=200,
    )
    user_policy = await _policy(
        admin_client,
        headers,
        subject_type="user",
        subject_key=user_id,
        period="month",
        max_queries=20,
        max_llm_tokens=500,
    )
    assert tenant_policy["subject_key"] == tenant_id
    assert role_policy["subject_key"] == role_code
    assert user_policy["subject_key"] == user_id

    effective = await admin_client.get(
        "/api/v1/admin/quota-policies/effective",
        params={"user_id": user_id, "period": "month"},
        headers=headers,
    )
    assert effective.status_code == 200, effective.text
    body = effective.json()
    assert body["role_keys"] == [role_code]
    assert body["effective"]["max_queries"] == 20
    assert body["source"]["max_queries"] == f"user:{user_id}"
    assert body["effective"]["max_rows"] == 1000
    assert body["source"]["max_rows"] == f"tenant:{tenant_id}"
    assert body["effective"]["max_llm_tokens"] == 500
    assert body["source"]["max_llm_tokens"] == f"user:{user_id}"
    assert body["effective"]["max_runtime_ms"] is None
    assert body["source"]["max_runtime_ms"] == "none"

    role_only = await admin_client.get(
        "/api/v1/admin/quota-policies/effective",
        params={"role_keys": role_code, "period": "month"},
        headers=headers,
    )
    assert role_only.status_code == 200
    assert role_only.json()["effective"]["max_queries"] == 50
    assert role_only.json()["source"]["max_queries"] == f"role:{role_code}"
    assert role_only.json()["effective"]["max_rows"] == 1000

    # Updating the user override wins again; delete falls back to role/tenant.
    updated = await admin_client.patch(
        f"/api/v1/admin/quota-policies/{user_policy['id']}",
        json={"max_queries": 5, "max_rows": 10},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["max_queries"] == 5
    effective = await admin_client.get(
        "/api/v1/admin/quota-policies/effective",
        params={"user_id": user_id},
        headers=headers,
    )
    assert effective.json()["effective"]["max_queries"] == 5
    assert effective.json()["effective"]["max_rows"] == 10
    assert effective.json()["source"]["max_rows"] == f"user:{user_id}"

    deleted = await admin_client.delete(
        f"/api/v1/admin/quota-policies/{user_policy['id']}", headers=headers
    )
    assert deleted.status_code == 204
    effective = await admin_client.get(
        "/api/v1/admin/quota-policies/effective",
        params={"user_id": user_id},
        headers=headers,
    )
    assert effective.json()["effective"]["max_queries"] == 50
    assert effective.json()["source"]["max_queries"] == f"role:{role_code}"

    listed = await admin_client.get(
        "/api/v1/admin/quota-policies",
        params={"subject_type": "role"},
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    # Same (tenant, subject, period) is a business conflict.
    duplicate = await admin_client.post(
        "/api/v1/admin/quota-policies",
        json={
            "subject_type": "tenant",
            "subject_key": tenant_id,
            "period": "month",
            "max_queries": 1,
        },
        headers=headers,
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "SMQ-QTA-002"

    assert (
        await admin_client.get("/api/v1/admin/quota-policies", headers=auth_header(limited_token))
    ).status_code == 403
