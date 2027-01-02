"""PG adapter against the real Podman PostgreSQL 16 instance."""

from __future__ import annotations

import json
import logging

import asyncpg
import pytest
from app.core.config import Settings
from app.core.errors import (
    DatasourceAuthError,
    DatasourceConnectionError,
)
from app.datasources.base import DatasourceTarget, ReadonlyProbe
from app.datasources.registry import create_adapter
from app.schemas.datasources import ProbeDetails, ProbeResponse
from fastapi.encoders import jsonable_encoder
from sqlalchemy.engine import make_url

from tests.conftest import TEST_DB_URL

PG_URL = make_url(TEST_DB_URL)
PG_DSN = TEST_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
PG_HOST = PG_URL.host or "localhost"
PG_PORT = PG_URL.port or 5432
PG_DATABASE = PG_URL.database or "smq_test"
PG_USER = PG_URL.username or "smq"
PG_PASSWORD = PG_URL.password or "smq"

SECRET_ENV = "SMQ_TEST_PG_SECRET"


def _settings() -> Settings:
    return Settings()


def _target(*, secret_ref: str = f"env:{SECRET_ENV}", port: int | None = None) -> DatasourceTarget:
    return DatasourceTarget(
        dialect="pg",
        host=PG_HOST,
        port=port or PG_PORT,
        database_name=PG_DATABASE,
        username=PG_USER,
        secret_ref=secret_ref,
        schema_name=None,
    )


def test_probe_response_serializes_for_pg_success() -> None:
    """R1 regression: POST /test on a successful PG probe serialises with the
    transaction axis and no 500 (mirrors the Doris regression coverage)."""
    probe = ReadonlyProbe(select_ok=True, write_rejected=True, tx_readonly=True)
    resp = ProbeResponse(
        ok=True,
        latency_ms=1.25,
        server_version="PostgreSQL 16.x",
        probe=ProbeDetails(**probe.as_dict()),
    )
    payload = jsonable_encoder(resp)
    assert payload["ok"] is True
    assert payload["probe"]["select_ok"] is True
    assert payload["probe"]["write_rejected"] is True
    assert payload["probe"]["tx_readonly"] is True
    # PG has no grants axis; omitted (None), not reported as false.
    assert "grants_ok" not in payload["probe"]


@pytest.fixture
def pg_secret(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(
        SECRET_ENV,
        json.dumps({"username": PG_USER, "password": PG_PASSWORD}),
    )
    return f"env:{SECRET_ENV}"


async def _probe_object_count() -> int:
    conn = await asyncpg.connect(PG_DSN)
    try:
        count = await conn.fetchval(
            "SELECT count(*) FROM pg_class WHERE relname = 'smq_probe_noop'"
        )
        assert isinstance(count, int)
        return count
    finally:
        await conn.close()


async def test_pg_adapter_ping_and_readonly_probe(pg_secret: str) -> None:
    adapter = create_adapter(_target(), _settings())
    try:
        await adapter.connect()
        latency = await adapter.ping()
        assert latency >= 0

        before = await _probe_object_count()
        result = await adapter.probe_readonly()
        after = await _probe_object_count()

        assert result.ok is True
        assert result.probe.select_ok is True
        assert result.probe.write_rejected is True
        assert result.probe.tx_readonly is True
        assert "PostgreSQL" in result.server_version
        assert result.latency_ms >= 0
        # The write probe must be rejected; it must not leave any object behind.
        assert before == after == 0
    finally:
        await adapter.close()


async def test_pg_row_limit_truncation(pg_secret: str) -> None:
    adapter = create_adapter(_target(), _settings())
    try:
        await adapter.connect()
        result = await adapter.run_select("SELECT generate_series(1, 10) AS n", row_limit=3)
        assert result.row_count == 3
        assert result.truncated is True
        assert result.columns == ["n"]

        default = await adapter.run_select("SELECT generate_series(1, 250) AS n")
        assert default.row_count == 200
        assert default.truncated is True

        capped = await adapter.run_select("SELECT generate_series(1, 250) AS n", row_limit=10_000)
        assert capped.row_count == 250
        assert capped.truncated is False
    finally:
        await adapter.close()


async def test_pg_auth_failure_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    leak_value = "Sup3rSecretLeakCheck!"
    monkeypatch.setenv(SECRET_ENV, json.dumps({"username": PG_USER, "password": leak_value}))
    adapter = create_adapter(_target(), _settings())
    try:
        await adapter.connect()
        with pytest.raises(DatasourceAuthError) as caught:
            await adapter.ping()
        assert caught.value.code == "SMQ-DS-002"
        assert leak_value not in caught.value.message
        assert leak_value not in str(caught.value.details)
    finally:
        await adapter.close()


async def test_pg_connection_failure_mapping(pg_secret: str) -> None:
    adapter = create_adapter(_target(port=5599), _settings())
    try:
        await adapter.connect()
        with pytest.raises(DatasourceConnectionError) as caught:
            await adapter.ping()
        assert caught.value.code == "SMQ-DS-001"
    finally:
        await adapter.close()


async def test_pg_credentials_never_logged(
    pg_secret: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    adapter = create_adapter(_target(), _settings())
    try:
        await adapter.connect()
        await adapter.probe_readonly()
    finally:
        await adapter.close()
    assert PG_PASSWORD not in caplog.text
