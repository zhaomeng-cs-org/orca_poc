"""Health/ops probes for both services."""

from __future__ import annotations

from httpx import AsyncClient


async def test_admin_healthz(admin_client: AsyncClient) -> None:
    response = await admin_client.get("/healthz")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["service"] == "admin-svc"
    assert body["status"] == "ok"
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["redis"] == "ok"
    datasources = body["checks"]["datasources"]
    assert set(datasources) >= {"verified", "unverified", "available"}
    assert datasources["verified"] >= 0


async def test_query_healthz(query_client: AsyncClient) -> None:
    response = await query_client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["service"] == "query-svc"


async def test_query_ping_public(query_client: AsyncClient) -> None:
    response = await query_client.get("/api/v1/query/ping")
    assert response.status_code == 200
    assert response.json() == {"service": "query-svc", "status": "ok"}


async def test_request_id_echo(admin_client: AsyncClient) -> None:
    response = await admin_client.get("/healthz", headers={"X-Request-ID": "trace-123"})
    assert response.headers["X-Request-ID"] == "trace-123"


async def test_unknown_route_uses_error_envelope(admin_client: AsyncClient) -> None:
    response = await admin_client.get("/api/v1/admin/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "SMQ-COMMON-404"
    assert "trace_id" in body["error"]
    assert "details" in body["error"]
