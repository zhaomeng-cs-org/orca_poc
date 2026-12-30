"""Export audit: current-snapshot re-guard and append-only per-page dp_export_sql."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.core.errors import ErrorCode
from app.export import activities, service
from app.export.activities import ExportDependencies, ExportPrincipal
from app.export.gateway import TemporalGateway
from app.models.query import ExportSql, ExportTask, QuerySession, QuerySql, QueryTurn
from app.models.semantic import Release
from app.sqlguard.guard import guard_sql
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from temporalio.exceptions import ApplicationError

from tests.conftest import auth_header, create_user, login
from tests.test_export import (
    SNAPSHOT,
    SQL,
    FakeDatasetExecutor,
    FakeProvider,
    FakeStorage,
    _create_release,
    _create_task,
    _rows,
    _tenant_id,
)

AUDIT_EMAIL = "export_audit_owner@example.com"
AUDIT_PASSWORD = "AuditPass123!"
SNAPSHOT_WITH_TENANT_COLUMN: dict[str, Any] = {
    **SNAPSHOT,
    "columns": [
        *SNAPSHOT["columns"],
        {"id": "c3", "table_id": "t1", "column_name": "tenant_id"},
    ],
}


async def _create_turn(
    app: FastAPI,
    *,
    user_id: uuid.UUID,
    release_id: uuid.UUID,
    draft_sql: str,
    rewritten_sql: str,
) -> uuid.UUID:
    tenant_id = await _tenant_id(app)
    async with app.state.session_factory() as session:
        query_session = QuerySession(
            tenant_id=tenant_id,
            user_id=user_id,
            release_id=release_id,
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
                release_id=release_id,
                draft_sql=draft_sql,
                rewritten_sql=rewritten_sql,
                sql_hash="0" * 64,
                dialect="pg",
                status="ok",
                row_count=5,
                duration_ms=12,
            )
        )
        await session.commit()
        return turn.id


async def _audit_owner(app: FastAPI) -> uuid.UUID:
    return await create_user(
        app,
        email=AUDIT_EMAIL,
        password=AUDIT_PASSWORD,
        permission_codes=["query:export", "query:run", "session:read:self"],
    )


@pytest.fixture
async def audit_owner(admin_app: FastAPI) -> uuid.UUID:
    return await _audit_owner(admin_app)


@pytest.fixture
async def audit_token(admin_client: AsyncClient, audit_owner: uuid.UUID) -> str:
    return await login(admin_client, AUDIT_EMAIL, AUDIT_PASSWORD)


def _install(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    *,
    dataset: FakeDatasetExecutor,
    storage: FakeStorage,
) -> ExportDependencies:
    deps = ExportDependencies(
        settings=app.state.settings,
        session_factory=app.state.session_factory,
        storage=storage,
        executor_provider=FakeProvider(dataset),
    )
    activities.configure(deps)
    monkeypatch.setattr(app.state, "export_deps", deps, raising=False)
    monkeypatch.setattr(
        app.state,
        "temporal_gateway",
        TemporalGateway(app.state.settings),
        raising=False,
    )
    return deps


async def _export_rows(app: FastAPI, export_id: uuid.UUID) -> list[ExportSql]:
    async with app.state.session_factory() as session:
        return list(
            (
                await session.scalars(
                    select(ExportSql)
                    .where(ExportSql.export_id == export_id)
                    .order_by(ExportSql.page_no, ExportSql.executed_at)
                )
            ).all()
        )


async def test_unchanged_snapshot_is_not_re_guarded(
    query_app: FastAPI,
    query_client: AsyncClient,
    audit_token: str,
    audit_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = await _tenant_id(query_app)
    release_id = await _create_release(query_app, SNAPSHOT)
    audited = guard_sql(SQL, "pg", SNAPSHOT, ExportPrincipal(tenant_id=tenant_id)).sql
    turn_id = await _create_turn(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        draft_sql=SQL,
        rewritten_sql=audited,
    )
    storage = FakeStorage()
    _install(
        query_app,
        monkeypatch,
        dataset=FakeDatasetExecutor(_rows(5)),
        storage=storage,
    )

    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(turn_id), "page_size": 2},
        headers=auth_header(audit_token),
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["re_guarded"] is False
    assert "policy_diff" not in body

    rows = await _export_rows(query_app, uuid.UUID(body["task_id"]))
    # page_no 0 is the COUNT(*) audit row; real pages follow.
    assert [row.page_no for row in rows] == [0, 1, 2, 3]
    assert all(row.re_guarded is False and row.policy_diff is None for row in rows)


async def test_changed_snapshot_reguards_and_executes_the_new_sql(
    query_app: FastAPI,
    query_client: AsyncClient,
    audit_token: str,
    audit_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id = await _tenant_id(query_app)
    release_id = await _create_release(query_app, SNAPSHOT_WITH_TENANT_COLUMN)
    audited = guard_sql(
        SQL, "pg", SNAPSHOT_WITH_TENANT_COLUMN, ExportPrincipal(tenant_id=tenant_id)
    ).sql
    turn_id = await _create_turn(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        draft_sql=SQL,
        rewritten_sql=audited,
    )

    # The release gains a row filter between generation and export.
    filtered = {
        **SNAPSHOT_WITH_TENANT_COLUMN,
        "access_policy": {
            "row_filters": [{"table_id": "t1", "table_name": "orders", "column": "tenant_id"}],
            "column_masks": [],
        },
    }
    async with query_app.state.session_factory() as session:
        release = await session.scalar(select(Release).where(Release.release_id == release_id))
        assert release is not None
        release.snapshot = filtered
        await session.commit()

    dataset = FakeDatasetExecutor(_rows(5))
    storage = FakeStorage()
    _install(query_app, monkeypatch, dataset=dataset, storage=storage)

    response = await query_client.post(
        "/api/v1/query/exports",
        json={"turn_id": str(turn_id), "page_size": 2},
        headers=auth_header(audit_token),
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    assert body["re_guarded"] is True
    # policy_diff is detail-only: launch/list responses stay small.
    assert "policy_diff" not in body
    detail = await query_client.get(
        f"/api/v1/query/exports/{body['task_id']}",
        headers=auth_header(audit_token),
    )
    assert detail.status_code == 200, detail.text
    diff = detail.json()["policy_diff"]
    assert diff["before_sql"] == audited
    assert "tenant_id" in diff["after_sql"]
    assert diff["after_sql"] != diff["before_sql"]
    assert diff["token_diff"]
    assert diff["applied_policies"]
    assert diff["truncated"] is False

    page_calls = [sql for sql, _, _ in dataset.calls if "__smq_count" not in sql]
    assert page_calls
    # The adapter saw the re-guarded statement, never the audited one.
    assert all("tenant_id" in sql for sql in page_calls)
    assert "tenant_id" not in audited

    rows = await _export_rows(query_app, uuid.UUID(body["task_id"]))
    assert rows[0].page_no == 0
    assert rows[0].details["audit_kind"] == "count"
    assert [row.executed_sql for row in rows if row.page_no >= 1] == page_calls
    assert all(row.re_guarded is True and row.policy_diff is not None for row in rows)


async def test_each_page_writes_one_export_sql_row(
    query_app: FastAPI,
    audit_owner: uuid.UUID,
) -> None:
    tenant_id = await _tenant_id(query_app)
    release_id = await _create_release(query_app, SNAPSHOT)
    audited = guard_sql(SQL, "pg", SNAPSHOT, ExportPrincipal(tenant_id=tenant_id)).sql
    turn_id = await _create_turn(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        draft_sql=SQL,
        rewritten_sql=audited,
    )
    dataset = FakeDatasetExecutor(_rows(5))
    deps = ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=FakeStorage(),
        executor_provider=FakeProvider(dataset),
    )
    activities.configure(deps)
    task_id = await _create_task(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        turn_id=turn_id,
        page_size=2,
    )

    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)
    for page_no in (1, 2):
        await activities.fetch_page({**payload, "page_no": page_no, "page_size": 2})

    rows = await _export_rows(query_app, task_id)
    assert [row.page_no for row in rows] == [0, 1, 2]
    count_row = rows[0]
    assert count_row.details["audit_kind"] == "count"
    assert count_row.executed_sql is not None and "__smq_count" in count_row.executed_sql
    assert count_row.row_count == 5
    page_calls = [sql for sql, _, _ in dataset.calls if "__smq_count" not in sql]
    page_rows = [row for row in rows if row.page_no >= 1]
    assert [row.executed_sql for row in page_rows] == page_calls
    assert [row.row_count for row in page_rows] == [2, 2]
    assert all(row.details["audit_kind"] == "page" for row in page_rows)
    assert all(row.tenant_id == tenant_id for row in rows)
    assert all(row.turn_id == turn_id for row in rows)
    assert all(row.duration_ms is not None and row.duration_ms >= 0 for row in rows)
    assert all(row.error_code is None for row in rows)


class _FailingPageExecutor(FakeDatasetExecutor):
    async def run_select(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        row_limit: int | None = None,
    ) -> Any:
        if "__smq_count" in sql:
            return await super().run_select(sql, params, row_limit)
        raise SQLAlchemyError("connection lost")


async def test_failed_page_is_recorded(
    query_app: FastAPI,
    audit_owner: uuid.UUID,
) -> None:
    release_id = await _create_release(query_app, SNAPSHOT)
    deps = ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=FakeStorage(),
        executor_provider=FakeProvider(_FailingPageExecutor(_rows(5))),
    )
    activities.configure(deps)
    task_id = await _create_task(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        page_size=2,
    )
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)

    with pytest.raises(ApplicationError) as caught:
        await activities.fetch_page({**payload, "page_no": 1, "page_size": 2})
    assert caught.value.non_retryable is False

    rows = await _export_rows(query_app, task_id)
    assert len(rows) == 2
    assert rows[0].page_no == 0  # COUNT(*) succeeded before the page failed
    assert rows[0].details["audit_kind"] == "count"
    row = rows[1]
    assert row.page_no == 1
    assert row.executed_sql is None  # failed before any statement reached the adapter
    assert row.error_code is not None
    assert "Database error during export" in (row.error_message or "")
    assert row.row_count is None
    assert row.duration_ms is not None

    async with query_app.state.session_factory() as session:
        task = await session.get(ExportTask, task_id)
        assert task is not None
        assert task.status != "succeeded"


async def test_missing_references_are_nulled_and_annotated(
    query_app: FastAPI,
) -> None:
    tenant_id = await _tenant_id(query_app)
    missing_export = uuid.uuid4()
    missing_turn = uuid.uuid4()
    await activities._record_page_audit(
        query_app.state.session_factory,
        tenant_id=tenant_id,
        export_id=missing_export,
        turn_id=missing_turn,
        page_no=1,
        re_guarded=False,
        policy_diff=None,
        executed_sql="SELECT 1 AS audit_probe",
        row_count=1,
        duration_ms=3,
    )
    async with query_app.state.session_factory() as session:
        row = await session.scalar(
            select(ExportSql).where(ExportSql.executed_sql == "SELECT 1 AS audit_probe")
        )
    assert row is not None
    assert row.export_id is None
    assert row.turn_id is None
    assert row.details["stale_refs"] == {
        "export_id": str(missing_export),
        "turn_id": str(missing_turn),
    }


def test_policy_diff_is_truncated_at_four_kib() -> None:
    before = "SELECT " + "x" * 10_000
    after = "SELECT " + "y" * 10_000
    diff = service._policy_diff(before, after, [])
    assert diff["truncated"] is True
    assert len(diff["before_sql"].encode("utf-8")) <= service.POLICY_DIFF_SQL_MAX_BYTES
    assert len(diff["after_sql"].encode("utf-8")) <= service.POLICY_DIFF_SQL_MAX_BYTES
    # The diff is derived from the bounded copies, so the whole payload stays
    # proportional to 4 KiB rather than to the original statement.
    assert diff["token_diff"]


async def test_openapi_exposes_reguard_fields(query_client: AsyncClient) -> None:
    spec = (await query_client.get("/api/v1/query/openapi.json")).json()
    schemas = spec["components"]["schemas"]
    detail_props = schemas["ExportRead"]["properties"]
    launch_props = schemas["ExportLaunch"]["properties"]
    assert {"re_guarded", "policy_diff"} <= set(detail_props)
    assert "re_guarded" in launch_props
    assert "policy_diff" not in launch_props


class _ExplodingPageExecutor(FakeDatasetExecutor):
    """COUNT succeeds; the page query raises a non-ApplicationError crash."""

    async def run_select(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        row_limit: int | None = None,
    ) -> Any:
        if "__smq_count" in sql:
            return await super().run_select(sql, params, row_limit)
        raise RuntimeError("driver exploded outside the AppError mapping")


async def test_non_application_error_page_crash_is_still_audited(
    query_app: FastAPI,
    audit_owner: uuid.UUID,
) -> None:
    release_id = await _create_release(query_app, SNAPSHOT)
    deps = ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=FakeStorage(),
        executor_provider=FakeProvider(_ExplodingPageExecutor(_rows(5))),
    )
    activities.configure(deps)
    task_id = await _create_task(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        page_size=2,
    )
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)

    with pytest.raises(RuntimeError, match="driver exploded"):
        await activities.fetch_page({**payload, "page_no": 1, "page_size": 2})

    rows = await _export_rows(query_app, task_id)
    assert len(rows) == 2
    assert rows[0].page_no == 0  # successful COUNT(*)
    failed = rows[1]
    assert failed.page_no == 1
    assert failed.error_code == str(ErrorCode.SQL_EXECUTION_FAILED)
    assert "RuntimeError: driver exploded" in (failed.error_message or "")
    assert failed.executed_sql is None


def _explode_format_cell(value: Any) -> str:
    raise ValueError(f"cannot format cell {value!r}")


async def test_permission_failure_page_leaves_exactly_one_null_sql_row(
    query_app: FastAPI,
    audit_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pre-existing permission failure path is unchanged: one NULL-SQL row."""
    release_id = await _create_release(query_app, SNAPSHOT)
    dataset = FakeDatasetExecutor(_rows(5))
    deps = ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=FakeStorage(),
        executor_provider=FakeProvider(dataset),
    )
    activities.configure(deps)
    task_id = await _create_task(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        page_size=2,
    )
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)

    async def revoked(*args: Any, **kwargs: Any) -> None:
        raise activities._permission_revoked("query:export_revoked")

    monkeypatch.setattr(activities, "_recheck_permission", revoked)
    with pytest.raises(ApplicationError) as caught:
        await activities.fetch_page({**payload, "page_no": 1, "page_size": 2})
    assert caught.value.type == str(ErrorCode.PERMISSIONS_CHANGED)
    assert all("__smq_count" in sql for sql, _, _ in dataset.calls)

    rows = await _export_rows(query_app, task_id)
    assert [row.page_no for row in rows] == [0, 1]
    failed = rows[1]
    assert failed.executed_sql is None
    assert failed.details["audit_kind"] == "page"
    assert "stage" not in failed.details  # permission path keeps its old shape
    assert failed.error_code == str(ErrorCode.PERMISSIONS_CHANGED)


async def test_format_failure_after_execution_still_records_the_executed_sql(
    query_app: FastAPI,
    audit_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The page SQL ran; a formatting crash must keep that SQL in the audit row."""
    release_id = await _create_release(query_app, SNAPSHOT)
    dataset = FakeDatasetExecutor(_rows(5))
    deps = ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=FakeStorage(),
        executor_provider=FakeProvider(dataset),
    )
    activities.configure(deps)
    task_id = await _create_task(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        page_size=2,
    )
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)

    monkeypatch.setattr(activities, "format_cell", _explode_format_cell)
    with pytest.raises(ValueError, match="cannot format cell"):
        await activities.fetch_page({**payload, "page_no": 1, "page_size": 2})

    page_calls = [sql for sql, _, _ in dataset.calls if "__smq_count" not in sql]
    assert len(page_calls) == 1  # the page really reached the adapter

    rows = await _export_rows(query_app, task_id)
    assert [row.page_no for row in rows] == [0, 1]
    count_row, failed = rows
    assert count_row.page_no == 0  # COUNT(*) row is unaffected
    assert count_row.details["audit_kind"] == "count"
    assert "stage" not in count_row.details
    assert failed.executed_sql == page_calls[0]  # exactly what the adapter received
    assert failed.details["audit_kind"] == "page"
    assert failed.details["stage"] == "format"
    assert failed.error_code == str(ErrorCode.INTERNAL_ERROR)
    assert "ValueError: cannot format cell" in (failed.error_message or "")


async def test_snapshot_load_crash_before_execution_records_null_sql_and_stage(
    query_app: FastAPI,
    audit_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unmapped pre-execution crash still leaves one NULL-SQL failed row."""
    release_id = await _create_release(query_app, SNAPSHOT)
    dataset = FakeDatasetExecutor(_rows(5))
    deps = ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=FakeStorage(),
        executor_provider=FakeProvider(dataset),
    )
    activities.configure(deps)
    task_id = await _create_task(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        page_size=2,
    )
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)

    async def exploding_snapshot(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("snapshot store unavailable")

    # Patch only the page-time load, so plan_pages above still succeeds.
    monkeypatch.setattr(activities, "_load_release_snapshot", exploding_snapshot)
    with pytest.raises(RuntimeError, match="snapshot store unavailable"):
        await activities.fetch_page({**payload, "page_no": 1, "page_size": 2})

    # Nothing but COUNT(*) reached the adapter: the page never executed.
    assert all("__smq_count" in sql for sql, _, _ in dataset.calls)

    rows = await _export_rows(query_app, task_id)
    assert [row.page_no for row in rows] == [0, 1]
    count_row, failed = rows
    assert count_row.page_no == 0
    assert count_row.details["audit_kind"] == "count"
    assert failed.page_no == 1
    assert failed.executed_sql is None
    assert failed.row_count is None
    assert failed.details["audit_kind"] == "page"
    assert failed.details["stage"] == "snapshot_load"
    assert failed.error_code == str(ErrorCode.INTERNAL_ERROR)
    assert "RuntimeError: snapshot store unavailable" in (failed.error_message or "")


async def test_missing_release_during_page_load_records_snapshot_stage(
    query_app: FastAPI,
    audit_owner: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RELEASE_NOT_FOUND is mapped, but it is still a snapshot-load failure."""
    release_id = await _create_release(query_app, SNAPSHOT)
    dataset = FakeDatasetExecutor(_rows(5))
    deps = ExportDependencies(
        settings=query_app.state.settings,
        session_factory=query_app.state.session_factory,
        storage=FakeStorage(),
        executor_provider=FakeProvider(dataset),
    )
    activities.configure(deps)
    task_id = await _create_task(
        query_app,
        user_id=audit_owner,
        release_id=release_id,
        page_size=2,
    )
    payload = {"task_id": str(task_id)}
    await activities.plan_pages(payload)

    real_load = activities._load_release_snapshot

    async def load_a_deleted_release(
        session_factory: Any, *, tenant_id: uuid.UUID, release_id: uuid.UUID | None
    ) -> dict[str, Any]:
        # Run the real loader against an id that no longer exists, which is the
        # same AppError(RELEASE_NOT_FOUND) a deleted release produces.
        return await real_load(session_factory, tenant_id=tenant_id, release_id=uuid.uuid4())

    # Patch only the page-time load, so plan_pages above still succeeds.
    monkeypatch.setattr(activities, "_load_release_snapshot", load_a_deleted_release)
    with pytest.raises(ApplicationError) as caught:
        await activities.fetch_page({**payload, "page_no": 1, "page_size": 2})
    assert caught.value.type == str(ErrorCode.RELEASE_NOT_FOUND)

    # Nothing but COUNT(*) reached the adapter: the page never executed.
    assert all("__smq_count" in sql for sql, _, _ in dataset.calls)

    rows = await _export_rows(query_app, task_id)
    assert [row.page_no for row in rows] == [0, 1]
    failed = rows[1]
    assert failed.page_no == 1
    assert failed.executed_sql is None
    assert failed.row_count is None
    assert failed.details["audit_kind"] == "page"
    assert failed.details["stage"] == "snapshot_load"
    assert failed.error_code == str(ErrorCode.RELEASE_NOT_FOUND)
