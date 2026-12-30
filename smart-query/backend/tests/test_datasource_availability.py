"""Query availability is computed on the server and enforced at every data door.

Architecture asked for a hard guarantee before a datasource is verified: the
turn API, a directly constructed request, a release that selects Doris, and
export preparation may not reach the Doris adapter. The adapter factory is
replaced with a probe that records the call and raises, so "zero calls while
unverified" is observable rather than implied.

Coverage is exactly the query turn, the executor provider and export
preparation. The admin probe endpoint (``POST /datasources/{id}/test``) is
deliberately **not** covered: dialing a datasource is its job, so patching
``app.query.execution.create_adapter`` cannot (and must not) intercept
``app.services.datasources.create_adapter``. The export test patches both known
import sites and asserts zero calls.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, cast

import pytest
import pytest_asyncio
from app.core.errors import DatasourceUnavailableError
from app.core.rbac import Principal
from app.datasources.availability import config_fingerprint
from app.export.activities import ExportDependencies
from app.export.service import prepare_export
from app.export.storage import ObjectStorage
from app.models.query import ExportTask, QuerySession, QuerySql, QueryTurn
from app.models.rbac import Tenant
from app.models.semantic import Datasource, Release
from app.query.execution import DatasourceExecutorProvider
from app.schemas.export import ExportCreate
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
        permission_codes=["query:run", "query:export", "session:read:self"],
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


async def test_unverified_doris_never_reaches_the_adapter_from_turn_or_provider(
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

    # Only the query/export import site. The admin probe endpoint imports
    # app.services.datasources.create_adapter on purpose (dialing is its job),
    # so it is out of scope here; the export test below patches both sites.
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


# ---------------------------------------------------------------------------
# PATCH invalidation: a connection-coordinate edit must re-open verification
# ---------------------------------------------------------------------------


async def _create_datasource_via_api(
    client: AsyncClient, token: str, *, dialect: str
) -> dict[str, Any]:
    payload = {
        "code": f"avail_{uuid.uuid4().hex[:10]}",
        "name": "api datasource",
        "dialect": dialect,
        "host": "localhost",
        "port": 5433 if dialect == "pg" else 9030,
        "database_name": "smq",
        "username": "smq",
        "secret_ref": SECRET,
    }
    response = await client.post(BASE, json=payload, headers=auth_header(token))
    assert response.status_code == 201, response.text
    return response.json()


async def _mark_probed_ok(app: FastAPI, datasource_id: uuid.UUID) -> None:
    async with app.state.session_factory() as session:
        datasource = await session.get(Datasource, datasource_id)
        assert datasource is not None
        datasource.status = "ok"
        datasource.last_tested_at = datetime.now(UTC)
        datasource.readonly_probe_json = {"select_ok": True, "note": "test"}
        await session.commit()


async def test_patch_connection_fields_invalidates_availability(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    availability_reader_token: str,
) -> None:
    headers = auth_header(availability_reader_token)
    created = await _create_datasource_via_api(
        admin_client, availability_reader_token, dialect="pg"
    )
    datasource_id = uuid.UUID(created["id"])
    await _mark_probed_ok(admin_app, datasource_id)

    # Renaming is not a connection coordinate: it must not invalidate.
    renamed = await admin_client.patch(
        f"{BASE}/{datasource_id}", json={"name": "renamed only"}, headers=headers
    )
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()
    assert body["status"] == "ok"
    assert body["query_available"] is True

    # Changing the host does invalidate: the probe described another target.
    patched = await admin_client.patch(
        f"{BASE}/{datasource_id}", json={"host": "pg-other.internal"}, headers=headers
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["host"] == "pg-other.internal"
    assert body["status"] == "unknown"
    assert body["verification_status"] == "unverified"
    assert body["last_tested_at"] is None
    assert body["readonly_probe_json"] is None
    assert body["query_available"] is False
    assert body["unavailable_reason"] == "datasource_unverified"

    # A separate, probed PG: changing the secret reference behaves the same.
    second = await _create_datasource_via_api(admin_client, availability_reader_token, dialect="pg")
    second_id = uuid.UUID(second["id"])
    await _mark_probed_ok(admin_app, second_id)
    patched = await admin_client.patch(
        f"{BASE}/{second_id}", json={"secret_ref": "env:SMQ_OTHER_SECRET"}, headers=headers
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["query_available"] is False
    assert patched.json()["unavailable_reason"] == "datasource_unverified"


async def test_patch_dialect_to_pg_does_not_admit_an_unverified_doris_row(
    admin_client: AsyncClient, availability_reader_token: str
) -> None:
    headers = auth_header(availability_reader_token)
    created = await _create_datasource_via_api(
        admin_client, availability_reader_token, dialect="doris"
    )
    assert created["query_available"] is False

    patched = await admin_client.patch(
        f"{BASE}/{created['id']}", json={"dialect": "pg"}, headers=headers
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["dialect"] == "pg"
    # The exploit this closes: pg used to be "verified by dialect" immediately,
    # admitting a target that was never probed.
    assert body["query_available"] is False
    assert body["unavailable_reason"] == "datasource_unverified"


async def test_out_of_band_coordinate_change_is_unavailable_until_reprobed(
    admin_client: AsyncClient,
    admin_app: FastAPI,
    availability_reader_token: str,
) -> None:
    created = await _create_datasource_via_api(
        admin_client, availability_reader_token, dialect="pg"
    )
    datasource_id = uuid.UUID(created["id"])
    assert created["query_available"] is True  # pg is the verified dialect

    # Fingerprint mismatch alone (no status reset): even a direct DB edit is
    # treated as "this target was never checked".
    async with admin_app.state.session_factory() as session:
        datasource = await session.get(Datasource, datasource_id)
        assert datasource is not None
        datasource.host = "pg-out-of-band.internal"
        await session.commit()

    listed = await _list_datasources(admin_client, availability_reader_token)
    assert listed[str(datasource_id)]["query_available"] is False
    assert listed[str(datasource_id)]["unavailable_reason"] == "datasource_unverified"

    # Re-admission (what a successful probe does) restores availability.
    async with admin_app.state.session_factory() as session:
        datasource = await session.get(Datasource, datasource_id)
        assert datasource is not None
        datasource.config_fingerprint = config_fingerprint(datasource)
        await session.commit()
    listed = await _list_datasources(admin_client, availability_reader_token)
    assert listed[str(datasource_id)]["query_available"] is True


async def test_patch_host_blocks_turns_until_the_datasource_is_reprobed(
    admin_app: FastAPI,
    admin_client: AsyncClient,
    query_app: FastAPI,
    streaming_query_client: AsyncClient,
    query_user: tuple[uuid.UUID, str],
    availability_reader_token: str,
) -> None:
    user_id, token = query_user
    created = await _create_datasource_via_api(
        admin_client, availability_reader_token, dialect="pg"
    )
    datasource_id = uuid.UUID(created["id"])
    snapshot = _snapshot(datasource_id, "pg", "unverified")
    session_id = await _seed_session(query_app, user_id=user_id, snapshot=snapshot)

    baseline = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "how many orders yesterday"},
        headers=auth_header(token),
    )
    assert baseline.status_code == 200, baseline.text

    patched = await admin_client.patch(
        f"{BASE}/{datasource_id}",
        json={"host": "pg-other.internal"},
        headers=auth_header(availability_reader_token),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["query_available"] is False

    blocked = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "how many orders yesterday"},
        headers=auth_header(token),
    )
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["error"]["details"]["reason"] == "datasource_unverified"

    # Simulate the successful probe's re-admission; the same session turns green.
    async with query_app.state.session_factory() as db:
        datasource = await db.get(Datasource, datasource_id)
        assert datasource is not None
        datasource.config_fingerprint = config_fingerprint(datasource)
        datasource.status = "ok"
        await db.commit()
    accepted = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "how many orders yesterday"},
        headers=auth_header(token),
    )
    assert accepted.status_code == 200, accepted.text


async def test_dialect_change_is_rejected_while_a_release_references_the_datasource(
    admin_client: AsyncClient,
    query_app: FastAPI,
    streaming_query_client: AsyncClient,
    query_user: tuple[uuid.UUID, str],
    availability_reader_token: str,
) -> None:
    user_id, token = query_user
    created = await _create_datasource_via_api(
        admin_client, availability_reader_token, dialect="doris"
    )
    datasource_id = uuid.UUID(created["id"])
    snapshot = _snapshot(datasource_id, "doris", "unverified")
    session_id = await _seed_session(query_app, user_id=user_id, snapshot=snapshot)

    response = await admin_client.patch(
        f"{BASE}/{datasource_id}",
        json={"dialect": "pg"},
        headers=auth_header(availability_reader_token),
    )
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "SMQ-DS-006"
    assert error["details"]["reason"] == "datasource_referenced_by_release"

    fetched = await admin_client.get(
        f"{BASE}/{datasource_id}", headers=auth_header(availability_reader_token)
    )
    assert fetched.json()["dialect"] == "doris"
    assert fetched.json()["query_available"] is False

    blocked = await streaming_query_client.post(
        f"/api/v1/query/sessions/{session_id}/turns",
        json={"question": "how many orders yesterday"},
        headers=auth_header(token),
    )
    assert blocked.status_code == 422
    assert blocked.json()["error"]["details"]["reason"] == "datasource_unverified"


# ---------------------------------------------------------------------------
# Export must fail before an ExportTask/audit row exists, with zero dials
# ---------------------------------------------------------------------------


async def _seed_exportable_turn(
    app: FastAPI,
    *,
    user_id: uuid.UUID,
    snapshot: dict[str, Any],
    dialect: str,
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
            turn_count=1,
        )
        session.add(query_session)
        await session.flush()
        turn = QueryTurn(
            tenant_id=tenant_id,
            session_id=query_session.id,
            turn_index=1,
            question="orders",
            status="done",
        )
        session.add(turn)
        await session.flush()
        session.add(
            QuerySql(
                tenant_id=tenant_id,
                turn_id=turn.id,
                release_id=release.release_id,
                draft_sql="SELECT id FROM orders",
                rewritten_sql="SELECT id FROM orders",
                sql_hash="0" * 64,
                dialect=dialect,
                status="ok",
                row_count=1,
                duration_ms=1,
            )
        )
        await session.commit()
        return turn.id


async def test_unavailable_datasource_export_is_422_before_a_task_or_adapter_call(
    query_app: FastAPI,
    streaming_query_client: AsyncClient,
    query_user: tuple[uuid.UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, token = query_user
    datasource_id = await _seed_datasource(query_app, dialect="doris")
    snapshot = {
        **_snapshot(datasource_id, "doris", "unverified"),
        # Keep the statement itself valid so the only possible blocker is the
        # availability guard: without it this request would proceed to a dial.
        "tables": [
            {
                "id": "t1",
                "datasource_id": str(datasource_id),
                "table_name": "orders",
                "is_visible": True,
            }
        ],
        "columns": [{"id": "c1", "table_id": "t1", "column_name": "id"}],
    }
    turn_id = await _seed_exportable_turn(
        query_app, user_id=user_id, snapshot=snapshot, dialect="doris"
    )

    # Both known import sites: export preparation must dial neither. The admin
    # probe endpoint shares services.datasources.create_adapter, so patching it
    # here is also what proves the export path never borrows that door.
    calls: list[tuple[str, tuple[Any, ...]]] = []

    def probe_adapter(name: str) -> Any:
        def _probe(*args: Any, **kwargs: Any) -> Any:
            calls.append((name, args))
            raise RuntimeError(f"probe reached the adapter via {name}")

        return _probe

    monkeypatch.setattr("app.query.execution.create_adapter", probe_adapter("execution"))
    monkeypatch.setattr("app.services.datasources.create_adapter", probe_adapter("service"))
    monkeypatch.setattr(
        query_app.state,
        "export_deps",
        ExportDependencies(
            settings=query_app.state.settings,
            session_factory=query_app.state.session_factory,
            # The guard fails before storage is touched.
            storage=cast(ObjectStorage, None),
        ),
        raising=False,
    )

    response = await streaming_query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(turn_id), "page_size": 2},
        headers=auth_header(token),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"]["reason"] == "datasource_unverified"
    assert calls == []

    async with query_app.state.session_factory() as db:
        count = await db.scalar(
            select(func.count()).select_from(ExportTask).where(ExportTask.turn_id == turn_id)
        )
    assert count == 0


async def test_available_at_submission_but_downgraded_is_still_blocked_by_the_provider(
    query_app: FastAPI,
    query_user: tuple[uuid.UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both layers must stay: submission-time 422 prevents a task row, the
    provider's runtime check protects an already-submitted export."""
    user_id, _token = query_user
    datasource_id = await _seed_datasource(query_app, dialect="pg", status="ok")
    snapshot = {
        **_snapshot(datasource_id, "pg", "unverified"),
        "tables": [
            {
                "id": "t1",
                "datasource_id": str(datasource_id),
                "table_name": "orders",
                "is_visible": True,
            }
        ],
        "columns": [{"id": "c1", "table_id": "t1", "column_name": "id"}],
    }
    turn_id = await _seed_exportable_turn(
        query_app, user_id=user_id, snapshot=snapshot, dialect="pg"
    )
    tenant_id = await _tenant_id(query_app)
    principal = Principal(
        user_id=user_id,
        tenant_id=tenant_id,
        email="availability-query@example.com",
        username="availability-query",
        display_name="availability query",
        is_superuser=False,
        status="active",
        perm_fp="test",
        permissions=frozenset({"query:export"}),
        roles=frozenset(),
        jti="test",
    )

    # Submission succeeds while the datasource is available (no task is created
    # here; prepare_export is the gate the HTTP route runs first).
    async with query_app.state.session_factory() as db:
        prepared = await prepare_export(db, principal, ExportCreate(turn_id=turn_id, page_size=2))
    assert prepared.turn.id == turn_id

    async with query_app.state.session_factory() as db:
        datasource = await db.get(Datasource, datasource_id)
        assert datasource is not None
        datasource.status = "failed"
        await db.commit()

    calls: list[tuple[Any, ...]] = []

    def probe_adapter(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise RuntimeError("probe reached the adapter after downgrade")

    monkeypatch.setattr("app.query.execution.create_adapter", probe_adapter)
    provider = DatasourceExecutorProvider(query_app.state.session_factory, query_app.state.settings)
    with pytest.raises(DatasourceUnavailableError) as blocked:
        await provider.open(snapshot)
    assert blocked.value.details["reason"] == "datasource_probe_failed"
    assert calls == []
