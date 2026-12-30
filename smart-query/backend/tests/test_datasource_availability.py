"""Query availability is computed on the server and enforced before the adapter.

Architecture asked for one hard guarantee: before a datasource is verified, no
path — the turn API, a directly constructed request, or a release that selects
Doris — may reach the Doris adapter. The adapter factory is replaced with a
probe that records the call and raises, so "zero calls while unverified" is
observable rather than implied.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from app.core.errors import DatasourceUnavailableError
from app.models.query import QuerySession, QueryTurn
from app.models.rbac import Tenant
from app.models.semantic import Datasource, Release
from app.query.execution import DatasourceExecutorProvider
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import func, select

from tests.conftest import auth_header, create_user, login
from tests.sse_client import StreamingASGITransport

BASE = "/api/v1/admin/datasources"
SECRET = "env:SMQ_TEST_AVAILABILITY_SECRET"


@pytest_asyncio.fixture
async def availability_reader_token(admin_app: FastAPI, admin_client: AsyncClient) -> str:
    email = "availability-reader@example.com"
    password = "AvailabilityPass123!"
    await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=["datasource:read", "datasource:write"],
    )
    return await login(admin_client, email, password)


@pytest_asyncio.fixture
async def streaming_query_client(query_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=StreamingASGITransport(query_app), base_url="http://query.test"
    ) as client:
        yield client


@pytest_asyncio.fixture
async def query_user(admin_app: FastAPI, admin_client: AsyncClient) -> tuple[uuid.UUID, str]:
    email = "availability-query@example.com"
    password = "AvailabilityQuery123!"
    user_id = await create_user(
        admin_app,
        email=email,
        password=password,
        permission_codes=["query:run", "session:read:self"],
    )
    return user_id, await login(admin_client, email, password)


async def _tenant_id(app: FastAPI) -> uuid.UUID:
    async with app.state.session_factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        return tenant.id


async def _seed_datasource(
    app: FastAPI,
    *,
    dialect: str,
    verification_status: str = "unverified",
    status: str = "unknown",
) -> uuid.UUID:
    tenant_id = await _tenant_id(app)
    async with app.state.session_factory() as session:
        datasource = Datasource(
            tenant_id=tenant_id,
            code=f"avail_{uuid.uuid4().hex[:10]}",
            name="availability datasource",
            dialect=dialect,
            host="localhost",
            port=5433 if dialect == "pg" else 9030,
            database_name="smq",
            username="smq",
            secret_ref=SECRET,
            status=status,
            verification_status=verification_status,
        )
        session.add(datasource)
        await session.commit()
        return datasource.id


def _snapshot(datasource_id: uuid.UUID, dialect: str, verification_status: str) -> dict[str, Any]:
    return {
        "datasources": [
            {
                "id": str(datasource_id),
                "code": f"ds_{dialect}",
                "name": f"{dialect} datasource",
                "dialect": dialect,
                "verification_status": verification_status,
            }
        ],
        "tables": [],
        "columns": [],
        "metrics": [],
        "synonyms": [],
        "access_policy": {"row_filters": [], "column_masks": []},
    }


async def _seed_session(
    app: FastAPI,
    *,
    user_id: uuid.UUID,
    snapshot: dict[str, Any],
) -> uuid.UUID:
    tenant_id = await _tenant_id(app)
    async with app.state.session_factory() as session:
        latest = await session.scalar(
            select(func.max(Release.version)).where(Release.tenant_id == tenant_id)
        )
        release = Release(
            tenant_id=tenant_id,
            version=int(latest or 0) + 1,
            snapshot=snapshot,
            snapshot_hash="0" * 64,
            status="published",
            published_at=datetime.now(UTC),
        )
        session.add(release)
        await session.flush()
        query_session = QuerySession(
            tenant_id=tenant_id,
            user_id=user_id,
            release_id=release.release_id,
            status="active",
        )
        session.add(query_session)
        await session.commit()
        return query_session.id


async def _list_datasources(client: AsyncClient, token: str) -> dict[str, dict[str, Any]]:
    response = await client.get(BASE, params={"limit": 200}, headers=auth_header(token))
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["items"]}


async def test_read_model_returns_server_computed_availability(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    availability_reader_token: str,
) -> None:
    pg_id = await _seed_datasource(admin_app, dialect="pg")
    doris_id = await _seed_datasource(admin_app, dialect="doris")
    items = await _list_datasources(admin_client, availability_reader_token)

    assert items[str(pg_id)]["query_available"] is True
    assert items[str(pg_id)]["unavailable_reason"] is None
    assert items[str(doris_id)]["query_available"] is False
    assert items[str(doris_id)]["unavailable_reason"] == "datasource_unverified"

    # The inputs are recomputed on every read: verify the Doris row, fail the PG
    # probe, and the same list must flip both verdicts.
    async with admin_app.state.session_factory() as session:
        doris = await session.get(Datasource, doris_id)
        pg = await session.get(Datasource, pg_id)
        assert doris is not None and pg is not None
        doris.verification_status = "verified"
        pg.status = "failed"
        await session.commit()

    items = await _list_datasources(admin_client, availability_reader_token)
    assert items[str(doris_id)]["query_available"] is True
    assert items[str(doris_id)]["unavailable_reason"] is None
    assert items[str(pg_id)]["query_available"] is False
    assert items[str(pg_id)]["unavailable_reason"] == "datasource_probe_failed"

    detail = await admin_client.get(
        f"{BASE}/{doris_id}", headers=auth_header(availability_reader_token)
    )
    assert detail.status_code == 200
    assert detail.json()["query_available"] is True


async def test_client_cannot_set_query_availability(
    admin_client: AsyncClient, availability_reader_token: str
) -> None:
    payload = {
        "code": f"forged_{uuid.uuid4().hex[:8]}",
        "name": "forged",
        "dialect": "pg",
        "host": "localhost",
        "port": 5433,
        "database_name": "smq",
        "username": "smq",
        "secret_ref": SECRET,
        "query_available": True,
        "unavailable_reason": None,
    }
    response = await admin_client.post(
        BASE, json=payload, headers=auth_header(availability_reader_token)
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "SMQ-COMMON-422"


async def test_unverified_doris_never_reaches_the_adapter(
    query_app: FastAPI,
    streaming_query_client: AsyncClient,
    query_user: tuple[uuid.UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, token = query_user
    datasource_id = await _seed_datasource(query_app, dialect="doris")
    snapshot = _snapshot(datasource_id, "doris", "unverified")
    session_id = await _seed_session(query_app, user_id=user_id, snapshot=snapshot)

    adapter_calls: list[tuple[Any, ...]] = []

    def probe_adapter(*args: Any, **kwargs: Any) -> Any:
        adapter_calls.append(args)
        raise RuntimeError("probe reached the Doris adapter")

    monkeypatch.setattr("app.query.execution.create_adapter", probe_adapter)
    monkeypatch.setattr(query_app.state, "turn_generator", None)

    # Entry 1: the turn API itself.
    response = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "how many orders yesterday"},
        headers=auth_header(token),
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["details"]["reason"] == "datasource_unverified"
    assert adapter_calls == []

    # A rejected turn must not be persisted either.
    async with query_app.state.session_factory() as db:
        pending = await db.scalar(
            select(func.count()).select_from(QueryTurn).where(QueryTurn.session_id == session_id)
        )
    assert pending == 0

    # Entry 2: a directly constructed provider, bypassing the HTTP layer.
    provider = DatasourceExecutorProvider(query_app.state.session_factory, query_app.state.settings)
    with pytest.raises(DatasourceUnavailableError) as blocked:
        await provider.open(snapshot)
    assert blocked.value.details["reason"] == "datasource_unverified"
    assert adapter_calls == []

    # Green control: once verified, the adapter factory *is* reached (the probe
    # raises on purpose, which proves execution got that far).
    async with query_app.state.session_factory() as db:
        datasource = await db.get(Datasource, datasource_id)
        assert datasource is not None
        datasource.verification_status = "verified"
        await db.commit()
    with pytest.raises(RuntimeError, match="probe reached the Doris adapter"):
        await provider.open(snapshot)
    assert len(adapter_calls) == 1

    # ...and the turn API accepts the turn instead of rejecting it.
    accepted = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "how many orders yesterday"},
        headers=auth_header(token),
    )
    assert accepted.status_code == 200, accepted.text


async def test_pg_datasource_is_unaffected(
    query_app: FastAPI,
    streaming_query_client: AsyncClient,
    query_user: tuple[uuid.UUID, str],
) -> None:
    user_id, token = query_user
    datasource_id = await _seed_datasource(query_app, dialect="pg")
    snapshot = _snapshot(datasource_id, "pg", "unverified")
    session_id = await _seed_session(query_app, user_id=user_id, snapshot=snapshot)

    response = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "how many orders yesterday"},
        headers=auth_header(token),
    )
    assert response.status_code == 200, response.text
