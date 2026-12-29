"""Health/ops probes for both services."""

from __future__ import annotations

from app.core.app_factory import _turn_capabilities
from app.core.config import Settings
from fastapi import FastAPI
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
    assert pool["mismatch"] is False


async def test_healthz_pool_mismatch_is_reported_not_raised(
    admin_app: FastAPI, admin_client: AsyncClient
) -> None:
    """Settings vs engine divergence must stay a diagnosis, not a 500."""
    original = admin_app.state.settings
    admin_app.state.settings = Settings(admin_db_pool_size=99, admin_db_max_overflow=42)
    try:
        response = await admin_client.get("/healthz")
    finally:
        admin_app.state.settings = original

    assert response.status_code == 200, response.text
    pool = response.json()["database_pool"]
    assert pool["mismatch"] is True
    # Engine values stay authoritative; configured values are only expected.
    assert pool["size"] == original.admin_db_pool_size
    assert pool["max_overflow"] == original.admin_db_max_overflow
    assert pool["capacity"] == pool["size"] + pool["max_overflow"]
    assert pool["configured_size"] == 99
    assert pool["configured_max_overflow"] == 42
    assert pool["expected_capacity"] == 141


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
    assert pool["mismatch"] is False
    assert body["mq_consumer"]["status"] == "disabled"
    assert isinstance(body["mq_metrics"], dict)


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
