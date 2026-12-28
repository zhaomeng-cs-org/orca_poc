"""Auth + RBAC end-to-end tests through the admin ASGI app."""

from __future__ import annotations

import uuid

from app.core.rbac import invalidate_permissions
from app.models.rbac import Permission, Role, RolePermission, User
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import delete, select

from tests.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    VIEWER_EMAIL,
    auth_header,
    create_user,
    login,
)

PERMISSIONS_PATH = "/api/v1/admin/rbac/permissions"


async def test_login_success(admin_client: AsyncClient) -> None:
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 3600
    assert body["user"]["email"] == ADMIN_EMAIL
    assert len(body["access_token"].split(".")) == 3
    assert body["perm_fp"]


async def test_login_wrong_password(admin_client: AsyncClient) -> None:
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={"email": ADMIN_EMAIL, "password": "definitely-wrong"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-001"


async def test_login_unknown_tenant(admin_client: AsyncClient) -> None:
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={
            "email": ADMIN_EMAIL,
            "password": ADMIN_PASSWORD,
            "tenant_code": "no-such-tenant",
        },
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-001"


async def test_missing_token_is_401(admin_client: AsyncClient) -> None:
    response = await admin_client.get(PERMISSIONS_PATH)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-002"


async def test_invalid_token_is_401(admin_client: AsyncClient) -> None:
    response = await admin_client.get(PERMISSIONS_PATH, headers=auth_header("not-a-real-jwt"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-003"


async def test_no_permission_is_403(admin_client: AsyncClient, limited_token: str) -> None:
    response = await admin_client.get(PERMISSIONS_PATH, headers=auth_header(limited_token))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "SMQ-RBAC-001"
    assert response.json()["error"]["details"]["required_permission"] == "cp:permission:read"


async def test_permission_granted_is_200(admin_client: AsyncClient, viewer_token: str) -> None:
    response = await admin_client.get(PERMISSIONS_PATH, headers=auth_header(viewer_token))
    assert response.status_code == 200, response.text
    codes = {item["code"] for item in response.json()}
    assert "cp:permission:read" in codes
    assert len(codes) >= 20


async def test_me_and_me_permissions(admin_client: AsyncClient, viewer_token: str) -> None:
    me = await admin_client.get("/api/v1/admin/auth/me", headers=auth_header(viewer_token))
    assert me.status_code == 200
    assert me.json()["email"] == VIEWER_EMAIL
    assert me.json()["is_superuser"] is False

    permissions = await admin_client.get(
        "/api/v1/admin/auth/me/permissions", headers=auth_header(viewer_token)
    )
    assert permissions.status_code == 200
    body = permissions.json()
    assert body["permissions"] == ["cp:permission:read"]
    assert body["perm_fp"]

    stale = await admin_client.get(
        PERMISSIONS_PATH,
        headers=auth_header(viewer_token + "tampered"),
    )
    assert stale.status_code == 401


async def test_rbac_change_invalidates_existing_token(
    admin_client: AsyncClient, admin_app: FastAPI
) -> None:
    email = "revoked@example.com"
    password = "RevokedPass123!"
    user_id: uuid.UUID = await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=["cp:permission:read"],
    )
    token = await login(admin_client, email, password)
    assert (await admin_client.get(PERMISSIONS_PATH, headers=auth_header(token))).status_code == 200

    factory = admin_app.state.session_factory
    cache = admin_app.state.permission_cache
    async with factory() as session:
        user = await session.get(User, user_id)
        assert user is not None
        role_ids = select(Role.id).where(
            Role.tenant_id == user.tenant_id, Role.code == f"role_{email.split('@')[0]}"
        )
        permission_id = await session.scalar(
            select(Permission.id).where(
                Permission.tenant_id == user.tenant_id,
                Permission.code == "cp:permission:read",
            )
        )
        assert permission_id is not None
        await session.execute(
            delete(RolePermission).where(
                RolePermission.role_id.in_(role_ids),
                RolePermission.permission_id == permission_id,
            )
        )
        await session.commit()

    # M1 role-management endpoints will call this on every RBAC mutation.
    await invalidate_permissions(cache, user_id)

    response = await admin_client.get(PERMISSIONS_PATH, headers=auth_header(token))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-006"


async def test_admin_app_does_not_serve_query_prefix(admin_client: AsyncClient) -> None:
    response = await admin_client.get("/api/v1/query/ping")
    assert response.status_code == 404


async def test_limited_user_cannot_login_after_disable(
    admin_client: AsyncClient, admin_app: FastAPI
) -> None:
    email = "disabled@example.com"
    password = "DisabledPass123!"
    user_id = await create_user(admin_app, email=email, password=password)
    token = await login(admin_client, email, password)

    factory = admin_app.state.session_factory
    async with factory() as session:
        user = await session.get(User, user_id)
        assert user is not None
        user.status = "disabled"
        await session.commit()

    response = await admin_client.post(
        "/api/v1/admin/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-005"

    # Existing token keeps working until the permission cache is invalidated;
    # M1 user-management endpoints must call invalidate_permissions().
    still_valid = await admin_client.get("/api/v1/admin/auth/me", headers=auth_header(token))
    assert still_valid.status_code == 200

    await invalidate_permissions(admin_app.state.permission_cache, user_id)
    stale = await admin_client.get("/api/v1/admin/auth/me", headers=auth_header(token))
    assert stale.status_code == 401
    assert stale.json()["error"]["code"] in {"SMQ-AUTH-005", "SMQ-AUTH-006"}
