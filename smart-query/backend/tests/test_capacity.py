"""Capacity guards: DB pool exhaustion maps to 503, imports are bounded."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from app.core.db import create_session_factory
from app.core.errors import install_exception_handlers
from app.services.import_gate import ImportGate
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.conftest import TEST_DB_URL, auth_header
from tests.test_semantic_import import _model, _yaml


async def test_pool_timeout_maps_to_503_smq_sys_001() -> None:
    """Occupy the only pooled connection; the next request times out as 503."""
    engine = create_async_engine(
        TEST_DB_URL,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.2,
        pool_pre_ping=True,
    )
    factory = create_session_factory(engine)
    probe_app = FastAPI()
    install_exception_handlers(probe_app)
    probe_app.state.session_factory = factory

    @probe_app.get("/probe")
    async def probe(request: Request) -> dict[str, bool]:
        async with request.app.state.session_factory() as session:
            await session.execute(text("SELECT 1"))
        return {"ok": True}

    held = await engine.connect()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=probe_app), base_url="http://probe.test"
        ) as client:
            response = await client.get("/probe")
    finally:
        await held.close()
        await engine.dispose()

    assert response.status_code == 503, response.text
    error = response.json()["error"]
    assert error["code"] == "SMQ-SYS-001"
    assert error["details"]["reason"] == "db_pool_timeout"
    assert error["details"]["retryable"] is True


async def test_same_model_import_is_exclusive(
    admin_client: AsyncClient,
    admin_token: str,
    semantic_datasource: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two concurrent imports of one model: one runs, the other gets 409."""
    from app.services.semantic_import import import_semantic

    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"], "gate_model")
    payload = {**_yaml(str(semantic_datasource["code"])), "dry_run": True}
    real_import = import_semantic
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_import(*args: Any, **kwargs: Any) -> Any:
        started.set()
        await release.wait()
        return await real_import(*args, **kwargs)

    monkeypatch.setattr("app.admin.api.v1.semantic.import_semantic", slow_import)

    async def post() -> Any:
        return await admin_client.post(
            f"/api/v1/admin/semantic-models/{model_id}/import",
            json=payload,
            headers=headers,
        )

    first = asyncio.create_task(post())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        second = await post()
        assert second.status_code == 409, second.text
        error = second.json()["error"]
        assert error["code"] == "SMQ-SEM-002"
        assert error["details"]["reason"] == "import_in_progress"
        assert error["details"]["model_id"] == model_id
        assert error["details"]["retryable"] is True
    finally:
        release.set()
    winner = await asyncio.wait_for(first, timeout=10)
    assert winner.status_code == 200, winner.text


async def test_import_over_global_limit_returns_429(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    admin_token: str,
    semantic_datasource: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Holding the only global slot makes another model's import 429."""
    headers = auth_header(admin_token)
    model_id = await _model(admin_client, headers, semantic_datasource["id"], "limit_model")
    payload = {**_yaml(str(semantic_datasource["code"])), "dry_run": True}

    settings = admin_app.state.settings
    monkeypatch.setattr(settings, "import_max_concurrency", 1)

    me = await admin_client.get("/api/v1/admin/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    tenant_id = uuid.UUID(me.json()["tenant"]["id"])

    gate = ImportGate(admin_app.state.redis, settings)
    occupied = gate.hold(tenant_id, uuid.uuid4())
    await occupied.__aenter__()
    try:
        response = await admin_client.post(
            f"/api/v1/admin/semantic-models/{model_id}/import",
            json=payload,
            headers=headers,
        )
    finally:
        await occupied.__aexit__(None, None, None)

    assert response.status_code == 429, response.text
    error = response.json()["error"]
    assert error["code"] == "SMQ-SYS-002"
    assert error["details"]["reason"] == "import_concurrency_limit"
    assert error["details"]["max_concurrency"] == 1
    assert error["details"]["retryable"] is True
