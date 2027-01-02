"""Datasource verify API: permission, tenant isolation, redaction, verified/unverified.

The adapter boundary is faked so these run without a live Doris/PG datasource
(other than the suite's own PostgreSQL used for the row store and RBAC). They
still need the CI PostgreSQL/Redis stack.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
import pytest_asyncio
from app.models.query import AuditQueryLog
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.engine import make_url

from tests.conftest import TEST_DB_URL, auth_header, create_user, login
from tests.test_datasource_crud import _payload

BASE = "/api/v1/admin/datasources"
SECRET_ENV = "SMQ_TEST_VERIFY_PG_SECRET"
LEAK_VALUE = "Sup3rVerifyLeak2027!"

PG_URL = make_url(TEST_DB_URL)
PG_PASSWORD = PG_URL.password or "smq"


class _OkAdapter:
    """Adapter that passes every smoke check (connect, select, write, truncation)."""

    def __init__(self) -> None:
        self.closed = False

    async def connect(self) -> None:
        return None

    async def probe_readonly(self) -> Any:
        from app.datasources.base import ProbeResult, ReadonlyProbe

        if getattr(self, "fail_probe", False):
            from app.core.errors import DatasourceProbeError

            raise DatasourceProbeError("boom")
        return ProbeResult(
            ok=True,
            latency_ms=1.0,
            server_version="5.7-doris",
            probe=ReadonlyProbe(
                select_ok=True, write_rejected=True, tx_readonly=True, grants_ok=True
            ),
        )

    async def run_select(
        self, sql: str, params: tuple[Any, ...] = (), row_limit: int | None = None
    ) -> Any:
        from app.datasources.base import SelectResult

        limit = max(1, row_limit or 1)
        rows = [{"n": i} for i in range(limit + 1)]
        return SelectResult(columns=["n"], rows=rows[:limit], truncated=True)

    async def close(self) -> None:
        self.closed = True


class _FailAdapter(_OkAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.fail_probe = True


@pytest.fixture
def pg_secret_ref(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(
        SECRET_ENV, json.dumps({"username": PG_URL.username or "smq", "password": PG_PASSWORD})
    )
    return f"env:{SECRET_ENV}"


@pytest_asyncio.fixture
async def verify_admin_token(admin_client: AsyncClient, admin_app: FastAPI) -> str:
    email = "verify-admin@example.com"
    password = "VerifyAdmin2027!"
    await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=["datasource:read", "datasource:write"],
    )
    return await login(admin_client, email, password)


async def _create(admin_client: AsyncClient, token: str, ref: str) -> dict[str, Any]:
    body = _payload(ref, dialect="doris", database_name="analytics")
    response = await admin_client.post(BASE, json=body, headers=auth_header(token))
    assert response.status_code == 201, response.text
    return response.json()


async def test_verify_requires_write_permission(
    admin_client: AsyncClient,
    limited_token: str,
    verify_admin_token: str,
    pg_secret_ref: str,
) -> None:
    # Create with a write-capable token, then attempt verification with a
    # principal that lacks datasource:write. require_permission runs before the
    # path handler, so even an existing id must 403 with the exact requirement.
    created = await _create(admin_client, verify_admin_token, pg_secret_ref)
    response = await admin_client.post(
        f"{BASE}/{created['id']}/verify", headers=auth_header(limited_token)
    )
    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "datasource:write"


async def test_verify_success_sets_verified_and_checks(
    admin_client: AsyncClient,
    verify_admin_token: str,
    pg_secret_ref: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.datasources.registry as registry

    monkeypatch.setattr(registry, "create_adapter", lambda *a, **k: _OkAdapter())
    created = await _create(admin_client, verify_admin_token, pg_secret_ref)
    datasource_id = created["id"]
    assert created["verification_status"] == "unverified"
    assert created["verified_at"] is None

    response = await admin_client.post(
        f"{BASE}/{datasource_id}/verify", headers=auth_header(verify_admin_token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verification_status"] == "verified"
    assert body["verified_at"] is not None
    assert len(body["checks"]) >= 5
    assert all(item["status"] == "pass" for item in body["checks"])
    assert body["failed_keys"] == []
    assert "password" not in response.text.lower() and LEAK_VALUE not in response.text

    # The read model reflects the promotion.
    read = await admin_client.get(
        f"{BASE}/{datasource_id}", headers=auth_header(verify_admin_token)
    )
    assert read.json()["verification_status"] == "verified"
    assert read.json()["verified_at"] is not None


async def test_verify_failure_keeps_unverified_and_records_failed(
    admin_client: AsyncClient,
    verify_admin_token: str,
    pg_secret_ref: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.datasources.registry as registry

    monkeypatch.setattr(registry, "create_adapter", lambda *a, **k: _FailAdapter())
    created = await _create(admin_client, verify_admin_token, pg_secret_ref)

    response = await admin_client.post(
        f"{BASE}/{created['id']}/verify", headers=auth_header(verify_admin_token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verification_status"] == "unverified"
    assert body["verified_at"] is None
    assert body["failed_keys"] == ["probe"]


async def test_verify_tenant_isolation_404_on_unknown(
    admin_client: AsyncClient,
    verify_admin_token: str,
) -> None:
    """A verify against an id the tenant does not own is not reachable."""
    response = await admin_client.post(
        f"{BASE}/{uuid.uuid4()}/verify", headers=auth_header(verify_admin_token)
    )
    assert response.status_code == 404


async def test_verify_writes_audit(
    admin_client: AsyncClient,
    verify_admin_token: str,
    pg_secret_ref: str,
    admin_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.datasources.registry as registry

    monkeypatch.setattr(registry, "create_adapter", lambda *a, **k: _OkAdapter())
    created = await _create(admin_client, verify_admin_token, pg_secret_ref)
    await admin_client.post(
        f"{BASE}/{created['id']}/verify", headers=auth_header(verify_admin_token)
    )

    factory = admin_app.state.session_factory
    async with factory() as session:
        row = await session.scalar(
            select(AuditQueryLog).where(AuditQueryLog.action == "datasource.verify")
        )
        assert row is not None
        assert row.status == "success"
        assert "verified" in row.detail["verification_status"]


def test_doris_verify_checks_include_read_only_auth_and_truncation() -> None:
    """The Doris read-only check key is read_only_auth (grants), and the
    row-limit truncation probe is a real pass, not a skipped fake."""
    import asyncio

    from app.core.config import Settings
    from app.services.datasources import _run_verify_checks_with_timeout

    adapter = _OkAdapter()

    async def go() -> list[Any]:
        return await _run_verify_checks_with_timeout(adapter, "doris", Settings())

    checks = asyncio.run(go())
    keys = [item.key for item in checks]
    assert "read_only_auth" in keys
    assert "readonly_transaction" not in keys
    assert "row_limit_truncation" in keys
    assert "error_code_mapping" in keys
    truncation = next(item for item in checks if item.key == "row_limit_truncation")
    assert truncation.status == "pass"
    read_auth = next(item for item in checks if item.key == "read_only_auth")
    assert read_auth.status == "pass"


async def test_verify_times_out_to_a_failed_check() -> None:
    import asyncio

    from app.core.config import Settings
    from app.services.datasources import _run_verify_checks_with_timeout

    class SlowAdapter(_OkAdapter):
        async def probe_readonly(self) -> Any:
            await asyncio.sleep(30)

    settings = Settings(datasource_verify_timeout_seconds=0.05)
    checks = await _run_verify_checks_with_timeout(SlowAdapter(), "doris", settings)
    assert [item.key for item in checks] == ["verify_timeout"]
    assert checks[0].status == "fail"

