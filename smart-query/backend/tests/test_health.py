"""Health/ops probes for both services."""

from __future__ import annotations

from app.core.app_factory import _turn_capabilities
from app.core.config import Settings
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
    pool = body["database_pool"]
    assert set(pool) >= {
        "size",
        "max_overflow",
        "capacity",
        "checked_out",
        "overflow",
        "waiting",
        "utilization",
        "pool_timeout_seconds",
    }
    assert pool["size"] >= 1
    assert pool["capacity"] == pool["size"] + pool["max_overflow"]
    assert 0 <= pool["checked_out"] <= pool["capacity"]
    assert pool["waiting"] >= 0
    assert 0.0 <= pool["utilization"] <= 1.0


async def test_query_healthz(query_client: AsyncClient) -> None:
    response = await query_client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "query-svc"
    capabilities = body["capabilities"]
    # Tests run with the deterministic mock generator: no role calls a model.
    assert capabilities["turn_generator"] == "mock"
    assert capabilities["model_roles"] == []
    assert capabilities["deterministic_roles"] == []
    assert capabilities["chart_llm_suggestion"] is False
    assert capabilities["max_tool_calls"] == 20
    pool = body["database_pool"]
    assert pool["configured_size"] == 25
    assert pool["size"] == 25
    assert pool["max_overflow"] == 10
    assert pool["capacity"] == 35


def test_health_capabilities_report_only_sql_as_model_role() -> None:
    capabilities = _turn_capabilities(
        Settings(turn_generator="agentscope", turn_chart_llm_suggestion=True)
    )
    assert capabilities == {
        "turn_generator": "agentscope",
        "model_roles": ["sql"],
        "deterministic_roles": ["intent", "plan", "format"],
        "chart_llm_suggestion": True,
        "max_tool_calls": 20,
    }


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
