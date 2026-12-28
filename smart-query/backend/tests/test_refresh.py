"""Refresh-token flow: rotation, revocation, RBAC re-seeding."""

from __future__ import annotations

import uuid

from app.core.rbac import invalidate_permissions
from app.models.rbac import Permission, Role, RolePermission, User
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from tests.conftest import auth_header, create_user, login_tokens

LOGIN_PATH = "/api/v1/admin/auth/login"
REFRESH_PATH = "/api/v1/admin/auth/refresh"
ME_PERMISSIONS_PATH = "/api/v1/admin/auth/me/permissions"


async def _login(client: AsyncClient, email: str, password: str) -> dict[str, object]:
    return await login_tokens(client, email, password)


async def _refresh(client: AsyncClient, refresh_token: str) -> dict[str, object]:
    response = await client.post(REFRESH_PATH, json={"refresh_token": refresh_token})
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def _str(value: object) -> str:
    assert isinstance(value, str)
    return value


async def test_refresh_returns_new_pair(admin_client: AsyncClient) -> None:
    from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD

    first = await _login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    second = await _refresh(admin_client, _str(first["refresh_token"]))

    assert set(second) == {
        "access_token",
        "refresh_token",
        "token_type",
        "expires_in",
        "user",
        "tenant",
    }
    assert second["expires_in"] == 1800
    assert second["access_token"] != first["access_token"]
    assert second["refresh_token"] != first["refresh_token"]

    me = await admin_client.get(
        "/api/v1/admin/auth/me", headers=auth_header(_str(second["access_token"]))
    )
    assert me.status_code == 200, me.text


async def test_old_refresh_token_is_not_replayable(admin_client: AsyncClient) -> None:
    from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD

    first = await _login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    old_refresh = _str(first["refresh_token"])
    await _refresh(admin_client, old_refresh)

    replay = await admin_client.post(REFRESH_PATH, json={"refresh_token": old_refresh})
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "SMQ-AUTH-007"


async def test_access_token_is_not_a_refresh_token(admin_client: AsyncClient) -> None:
    from tests.conftest import ADMIN_EMAIL, ADMIN_PASSWORD

    first = await _login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)
    response = await admin_client.post(
        REFRESH_PATH, json={"refresh_token": _str(first["access_token"])}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-008"

    # ...and a refresh token cannot be used as an access token either.
    me = await admin_client.get(
        "/api/v1/admin/auth/me", headers=auth_header(_str(first["refresh_token"]))
    )
    assert me.status_code == 401


async def test_invalid_garbage_refresh_token(admin_client: AsyncClient) -> None:
    response = await admin_client.post(REFRESH_PATH, json={"refresh_token": "not-a-jwt"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-008"


async def test_refresh_after_rbac_change_reseeds_permissions(
    admin_client: AsyncClient, admin_app: FastAPI
) -> None:
    email = "refresh-rbac@example.com"
    password = "RefreshRbac123!"
    user_id: uuid.UUID = await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=["role:read"],
    )
    tokens = await _login(admin_client, email, password)
    old_access = _str(tokens["access_token"])
    refresh_token = _str(tokens["refresh_token"])

    # Grant one more permission to the user's demo role.
    factory = admin_app.state.session_factory
    async with factory() as session:
        user = await session.get(User, user_id)
        assert user is not None
        role = await session.scalar(
            select(Role).where(
                Role.tenant_id == user.tenant_id, Role.code == f"role_{email.split('@')[0]}"
            )
        )
        assert role is not None
        permission = await session.scalar(
            select(Permission).where(
                Permission.tenant_id == user.tenant_id,
                Permission.code == "session:read:self",
            )
        )
        assert permission is not None
        session.add(
            RolePermission(tenant_id=user.tenant_id, role_id=role.id, permission_id=permission.id)
        )
        await session.commit()

    await invalidate_permissions(admin_app.state.permission_cache, user_id)

    stale = await admin_client.get(ME_PERMISSIONS_PATH, headers=auth_header(old_access))
    assert stale.status_code == 401
    assert stale.json()["error"]["code"] == "SMQ-AUTH-006"
    assert stale.json()["error"]["details"]["reason"] == "perm_changed"

    refreshed = await _refresh(admin_client, refresh_token)
    new_access = _str(refreshed["access_token"])
    permissions = await admin_client.get(ME_PERMISSIONS_PATH, headers=auth_header(new_access))
    assert permissions.status_code == 200, permissions.text
    body = permissions.json()
    assert set(body["permissions"]) == {"role:read", "session:read:self"}
    assert body["perm_fingerprint"]


async def test_batch_revoke_invalidates_refresh_tokens(
    admin_client: AsyncClient, admin_app: FastAPI
) -> None:
    email = "refresh-revoked@example.com"
    password = "RefreshRevoked123!"
    user_id: uuid.UUID = await create_user(admin_app, email=email, password=password)
    tokens = await _login(admin_client, email, password)

    await admin_app.state.refresh_store.revoke_all_for_user(user_id)

    response = await admin_client.post(
        REFRESH_PATH, json={"refresh_token": _str(tokens["refresh_token"])}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-007"


async def test_refresh_rejects_disabled_user(admin_client: AsyncClient, admin_app: FastAPI) -> None:
    email = "refresh-disabled@example.com"
    password = "RefreshDisabled123!"
    user_id: uuid.UUID = await create_user(admin_app, email=email, password=password)
    tokens = await _login(admin_client, email, password)

    factory = admin_app.state.session_factory
    async with factory() as session:
        user = await session.get(User, user_id)
        assert user is not None
        user.status = "disabled"
        await session.commit()

    response = await admin_client.post(
        REFRESH_PATH, json={"refresh_token": _str(tokens["refresh_token"])}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-005"
