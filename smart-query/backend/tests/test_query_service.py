"""query-svc: independent app, shared RBAC enforcement."""

from __future__ import annotations

from httpx import AsyncClient

from tests.conftest import auth_header


async def test_whoami_requires_token(query_client: AsyncClient) -> None:
    response = await query_client.get("/api/v1/query/whoami")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "SMQ-AUTH-002"


async def test_whoami_denied_without_permission(
    query_client: AsyncClient, limited_token: str
) -> None:
    response = await query_client.get("/api/v1/query/whoami", headers=auth_header(limited_token))
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "session:read:self"


async def test_whoami_allowed_for_superuser(query_client: AsyncClient, admin_token: str) -> None:
    response = await query_client.get("/api/v1/query/whoami", headers=auth_header(admin_token))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["service"] == "query-svc"
    assert body["username"]
    assert body["tenant_id"]
    assert body["perm_fingerprint"]


async def test_query_app_does_not_serve_admin_prefix(query_client: AsyncClient) -> None:
    response = await query_client.post(
        "/api/v1/admin/auth/login",
        json={"email": "x@example.com", "password": "irrelevant"},
    )
    assert response.status_code == 404


async def test_openapi_paths_are_service_scoped(
    admin_client: AsyncClient, query_client: AsyncClient
) -> None:
    admin_spec = (await admin_client.get("/api/v1/admin/openapi.json")).json()
    query_spec = (await query_client.get("/api/v1/query/openapi.json")).json()

    admin_paths = set(admin_spec["paths"])
    query_paths = set(query_spec["paths"])

    assert "/api/v1/admin/auth/login" in admin_paths
    assert "/api/v1/admin/rbac/permissions" in admin_paths
    assert "/api/v1/query/ping" in query_paths
    assert "/api/v1/admin/auth/refresh" in admin_paths
    assert not any(path.startswith("/api/v1/query") for path in admin_paths)
    assert not any(path.startswith("/api/v1/admin") for path in query_paths)
    assert all(path.startswith(("/api/v1/admin", "/healthz", "/")) for path in admin_paths)
