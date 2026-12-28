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
    login_tokens,
)

PERMISSIONS_PATH = "/api/v1/admin/rbac/permissions"

EXPECTED_CODES = {
    "semantic:read",
    "semantic:write",
    "semantic:publish",
    "metric:read",
    "metric:write",
    "metric:approve",
    "datasource:read",
    "datasource:write",
    "datasource:test",
    "agent:read",
    "agent:write",
    "agent:publish",
    "release:read",
    "release:publish",
    "release:rollback",
    "query:run",
    "query:export",
    "session:read:self",
    "session:read:all",
    "audit:read",
    "quota:read",
    "quota:write",
    "user:read",
    "user:write",
    "role:read",
    "role:write",
}


async def test_login_success(admin_client: AsyncClient) -> None:
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={"username": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 200, response.text
    body = response.json()

    # Frozen TokenResponse contract (no extra legacy keys such as perm_fp).
    assert set(body) == {
        "access_token",
        "refresh_token",
        "token_type",
        "expires_in",
        "user",
        "tenant",
    }
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 1800
    assert set(body["user"]) == {"id", "username", "display_name"}
    assert body["user"]["username"] == ADMIN_EMAIL
    assert body["user"]["display_name"]
    assert set(body["tenant"]) == {"id", "code"}
    assert body["tenant"]["code"] == "default"
    assert len(body["access_token"].split(".")) == 3
    assert len(body["refresh_token"].split(".")) == 3


async def test_login_explicit_tenant_code(admin_client: AsyncClient) -> None:
    body = await login_tokens(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD, tenant_code="default")
    tenant = body["tenant"]
    assert isinstance(tenant, dict)
    assert tenant["code"] == "default"


async def test_login_wrong_password(admin_client: AsyncClient) -> None:
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={"username": ADMIN_EMAIL, "password": "definitely-wrong"},
    )
    assert response.status_code == 401
    error = response.json()["error"]
    assert error["code"] == "SMQ-AUTH-001"
    assert error["trace_id"]
    assert error["details"] == {}


async def test_login_unknown_tenant(admin_client: AsyncClient) -> None:
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={
            "username": ADMIN_EMAIL,
            "password": ADMIN_PASSWORD,
            "tenant_code": "no-such-tenant",
        },
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-001"


async def test_login_has_no_email_parameter(admin_client: AsyncClient) -> None:
    """The single login path takes ``username``; ``email`` is not accepted."""
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
    )
    assert response.status_code == 422
    fields = {item["field"] for item in response.json()["error"]["details"]["field_errors"]}
    assert "body.username" in fields


async def test_missing_token_is_401(admin_client: AsyncClient) -> None:
    response = await admin_client.get(PERMISSIONS_PATH)
    assert response.status_code == 401
    body = response.json()
    assert body["error"]["code"] == "SMQ-AUTH-002"
    assert body["error"]["trace_id"]


async def test_invalid_token_is_401(admin_client: AsyncClient) -> None:
    response = await admin_client.get(PERMISSIONS_PATH, headers=auth_header("not-a-real-jwt"))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-003"


async def test_validation_error_uses_field_errors(admin_client: AsyncClient) -> None:
    response = await admin_client.post(
        "/api/v1/admin/auth/login",
        json={"username": "not-an-email", "password": ""},
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "SMQ-COMMON-422"
    field_errors = body["error"]["details"]["field_errors"]
    assert isinstance(field_errors, list) and field_errors
    fields = {item["field"] for item in field_errors}
    assert "body.username" in fields
    assert "body.password" in fields
    for item in field_errors:
        assert set(item) == {"field", "message", "type"}


async def test_no_permission_is_403(admin_client: AsyncClient, limited_token: str) -> None:
    response = await admin_client.get(PERMISSIONS_PATH, headers=auth_header(limited_token))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "SMQ-RBAC-001"
    assert response.json()["error"]["details"]["required_permission"] == "role:read"


async def test_permission_granted_is_200(admin_client: AsyncClient, viewer_token: str) -> None:
    response = await admin_client.get(PERMISSIONS_PATH, headers=auth_header(viewer_token))
    assert response.status_code == 200, response.text
    codes = {item["code"] for item in response.json()}
    assert "role:read" in codes
    # Migration 0004 must leave exactly the approved catalogue, no cp:/dp: codes.
    assert codes == EXPECTED_CODES
    assert not any(code.startswith(("cp:", "dp:")) for code in codes)


async def test_me_and_me_permissions_are_flat(admin_client: AsyncClient, viewer_token: str) -> None:
    me = await admin_client.get("/api/v1/admin/auth/me", headers=auth_header(viewer_token))
    assert me.status_code == 200
    me_body = me.json()
    assert me_body["username"] == VIEWER_EMAIL
    assert me_body["tenant"]["code"] == "default"
    assert me_body["roles"] == ["role_viewer"]
    assert me_body["is_superuser"] is False

    permissions = await admin_client.get(
        "/api/v1/admin/auth/me/permissions", headers=auth_header(viewer_token)
    )
    assert permissions.status_code == 200
    body = permissions.json()
    # Flat permission list + display-only roles; no role-group nesting.
    assert set(body) == {"permissions", "roles", "perm_fingerprint"}
    assert body["permissions"] == ["role:read"]
    assert body["roles"] == ["role_viewer"]
    assert body["perm_fingerprint"]

    stale = await admin_client.get(
        PERMISSIONS_PATH,
        headers=auth_header(viewer_token + "tampered"),
    )
    assert stale.status_code == 401


async def test_tenant_header_is_ignored(admin_client: AsyncClient) -> None:
    """Tenant is resolved once at login; request headers cannot switch it."""
    token = await login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    response = await admin_client.get(
        "/api/v1/admin/auth/me",
        headers={
            **auth_header(token),
            "X-Tenant-Id": str(uuid.uuid4()),
            "X-Tenant-Code": "no-such-tenant",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["tenant"]["code"] == "default"


async def test_rbac_change_invalidates_existing_token(
    admin_client: AsyncClient, admin_app: FastAPI
) -> None:
    email = "revoked@example.com"
    password = "RevokedPass123!"
    user_id: uuid.UUID = await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=["role:read"],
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
                Permission.code == "role:read",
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
    error = response.json()["error"]
    assert error["code"] == "SMQ-AUTH-006"
    assert error["details"]["reason"] == "perm_changed"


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
        "/api/v1/admin/auth/login", json={"username": email, "password": password}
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
