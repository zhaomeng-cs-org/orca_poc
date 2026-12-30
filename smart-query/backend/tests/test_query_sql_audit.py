"""``dp_query_sql``: every turn leaves an auditable, non-repudiable row."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from app.core.config import Settings
from app.datasources.base import SelectResult
from app.models.query import QuerySession, QuerySql, QueryTurn
from app.models.rbac import Tenant
from app.models.semantic import Datasource, Release
from app.query.orchestrator import AgentTurnGenerator
from app.schemas.query import ClarifyEvent, DoneEvent, ErrorEvent, SqlCheckedEvent
from app.services.query import finish_turn
from app.services.query_audit import SqlAuditRecord, SqlTurnRecorder, upsert_sql_record
from sqlalchemy import func, select

from tests.test_query_orchestrator import (
    DATASOURCE_ID,
    FakeExecutor,
    FakeLlmClient,
    FakeProvider,
    _context,
    _drain,
    _snapshot,
)


class InspectingExecutor(FakeExecutor):
    """Records the audit row's status at the moment SQL is executed."""

    def __init__(self, factory: Any, turn_id: uuid.UUID) -> None:
        super().__init__()
        self.factory = factory
        self.turn_id = turn_id
        self.observed_status: str | None = None
        self.observed_draft: str | None = None

    async def run_select(
        self,
        sql: str,
        params: Any = (),
        row_limit: int | None = None,
    ) -> SelectResult:
        async with self.factory() as session:
            row = await session.scalar(select(QuerySql).where(QuerySql.turn_id == self.turn_id))
            self.observed_status = None if row is None else row.status
            self.observed_draft = None if row is None else row.draft_sql
        return await super().run_select(sql, params, row_limit)


async def _seed_turn(app: Any) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    factory = app.state.session_factory
    async with factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None
        datasource_id = uuid.UUID(DATASOURCE_ID)
        if await session.get(Datasource, datasource_id) is None:
            session.add(
                Datasource(
                    id=datasource_id,
                    tenant_id=tenant.id,
                    code=f"audit-ds-{tenant.id.hex[:6]}",
                    name="audit datasource",
                    dialect="pg",
                    host="localhost",
                    port=5433,
                    database_name="smq",
                    username="smq",
                    secret_ref="env:SMQ_TEST_AUDIT_SECRET",
                )
            )
        latest = await session.scalar(
            select(func.max(Release.version)).where(Release.tenant_id == tenant.id)
        )
        release = Release(
            tenant_id=tenant.id,
            version=int(latest or 0) + 1,
            snapshot=_snapshot(),
            snapshot_hash="0" * 64,
            status="published",
            published_at=datetime.now(UTC),
        )
        session.add(release)
        await session.flush()
        query_session = QuerySession(
            tenant_id=tenant.id, user_id=None, release_id=release.release_id, status="active"
        )
        session.add(query_session)
        await session.flush()
        turn = QueryTurn(
            tenant_id=tenant.id,
            session_id=query_session.id,
            turn_index=1,
            question="最近7天订单量",
            status="pending",
        )
        session.add(turn)
        await session.commit()
        return tenant.id, query_session.id, turn.id, release.release_id


def _wired_context(
    app: Any,
    *,
    tenant_id: uuid.UUID,
    session_id: uuid.UUID,
    turn_id: uuid.UUID,
    release_id: uuid.UUID,
    question: str = "最近7天订单量",
    clarification: str | None = None,
) -> Any:
    recorder = SqlTurnRecorder(
        app.state.session_factory,
        turn_id=turn_id,
        tenant_id=tenant_id,
        release_id=release_id,
        perm_fp="fp-snapshot-1",
        roles=("analyst", "viewer"),
        persist_now=True,
    )
    return replace(
        _context(question, clarification=clarification),
        tenant_id=tenant_id,
        user_id=uuid.uuid4(),
        session_id=session_id,
        turn_id=turn_id,
        release_id=release_id,
        perm_fp="fp-snapshot-1",
        roles=("analyst", "viewer"),
        sql_recorder=recorder,
    )


def _generator(
    app: Any, responses: list[str] | dict[str, str], *, executor: FakeExecutor | None = None
) -> tuple[AgentTurnGenerator, FakeProvider]:
    provider = FakeProvider(executor)
    generator = AgentTurnGenerator(
        Settings(turn_chart_llm_suggestion=False, turn_llm_max_calls=3),
        llm_client=FakeLlmClient(responses),
        executor_provider=provider,
        session_factory=app.state.session_factory,
    )
    return generator, provider


async def _row(app: Any, turn_id: uuid.UUID) -> QuerySql:
    async with app.state.session_factory() as session:
        row = await session.scalar(select(QuerySql).where(QuerySql.turn_id == turn_id))
    assert row is not None, "turn has no dp_query_sql row"
    return row


async def test_success_turn_writes_ok_row_matching_sql_checked(admin_app: Any) -> None:
    tenant_id, session_id, turn_id, release_id = await _seed_turn(admin_app)
    sql = "SELECT count(*) AS v FROM orders WHERE orders.created_at >= now() - interval '7 days'"
    ctx = _wired_context(
        admin_app,
        tenant_id=tenant_id,
        session_id=session_id,
        turn_id=turn_id,
        release_id=release_id,
    )
    generator, _ = _generator(admin_app, {"最近7天订单量": sql})
    events = await _drain(generator, ctx)
    assert isinstance(events[-1], DoneEvent)
    checked = next(event for event in events if isinstance(event, SqlCheckedEvent))

    row = await _row(admin_app, turn_id)
    assert row.status == "ok"
    assert row.draft_sql == sql
    assert row.rewritten_sql == checked.sql_rewritten
    assert row.row_count == 1
    assert row.duration_ms is not None and row.duration_ms >= 0
    assert row.error_code is None
    assert row.release_id is not None
    assert row.perm_fp == "fp-snapshot-1"
    assert row.role_snapshot == ["analyst", "viewer"]
    assert row.datasource_id is not None


async def test_sql_row_exists_before_execution(admin_app: Any) -> None:
    tenant_id, session_id, turn_id, release_id = await _seed_turn(admin_app)
    sql = "SELECT count(*) AS v FROM orders"
    executor = InspectingExecutor(admin_app.state.session_factory, turn_id)
    ctx = _wired_context(
        admin_app,
        tenant_id=tenant_id,
        session_id=session_id,
        turn_id=turn_id,
        release_id=release_id,
    )
    generator, _ = _generator(admin_app, {"最近7天订单量": sql}, executor=executor)
    events = await _drain(generator, ctx)
    assert isinstance(events[-1], DoneEvent)
    assert executor.observed_status == "running"
    assert executor.observed_draft == sql


async def test_blocked_turn_writes_rule_and_never_executes(admin_app: Any) -> None:
    tenant_id, session_id, turn_id, release_id = await _seed_turn(admin_app)
    sql = "SELECT orders.internal_note FROM orders"
    executor = FakeExecutor()
    ctx = _wired_context(
        admin_app,
        tenant_id=tenant_id,
        session_id=session_id,
        turn_id=turn_id,
        release_id=release_id,
    )
    generator, _ = _generator(admin_app, {"最近7天订单量": sql}, executor=executor)
    events = await _drain(generator, ctx)
    assert isinstance(events[-1], ErrorEvent)
    assert events[-1].code == "SMQ-DP-006"
    assert executor.calls == 0

    row = await _row(admin_app, turn_id)
    assert row.status == "blocked"
    assert row.error_code == "SMQ-DP-006"
    assert row.details["rule"] == "column_not_allowed"
    assert row.draft_sql == sql
    assert row.rewritten_sql is None


async def test_execution_failure_writes_failed_and_error_code(admin_app: Any) -> None:
    tenant_id, session_id, turn_id, release_id = await _seed_turn(admin_app)
    sql = "SELECT count(*) AS v FROM orders"
    executor = FakeExecutor(fail_times=3)
    ctx = _wired_context(
        admin_app,
        tenant_id=tenant_id,
        session_id=session_id,
        turn_id=turn_id,
        release_id=release_id,
    )
    generator, _ = _generator(admin_app, {"最近7天订单量": sql}, executor=executor)
    events = await _drain(generator, ctx)
    assert isinstance(events[-1], ErrorEvent)
    assert executor.calls == 3

    row = await _row(admin_app, turn_id)
    assert row.status == "failed"
    assert row.error_code == "SMQ-DP-005"
    assert row.rewritten_sql is not None
    assert row.details["reason"] == "execution_failed"


async def test_clarify_turn_writes_reasoning_without_sql(admin_app: Any) -> None:
    tenant_id, session_id, turn_id, release_id = await _seed_turn(admin_app)
    ctx = _wired_context(
        admin_app,
        tenant_id=tenant_id,
        session_id=session_id,
        turn_id=turn_id,
        release_id=release_id,
        question="最近7天退款率",
    )
    generator, provider = _generator(admin_app, {})
    events = await _drain(generator, ctx)
    assert isinstance(events[-1], ClarifyEvent)
    assert provider.executor.calls == 0

    row = await _row(admin_app, turn_id)
    assert row.status == "clarify"
    assert row.draft_sql is None
    assert row.rewritten_sql is None
    assert row.details["clarify_question"]
    assert row.details["field"] == "metric"
    assert row.details["ambiguity"]


async def test_malicious_sql_in_details_is_stored_verbatim(admin_app: Any) -> None:
    """Blocked drafts are the most valuable audit evidence and must survive."""
    tenant_id, session_id, turn_id, release_id = await _seed_turn(admin_app)
    sql = "DROP TABLE orders"
    ctx = _wired_context(
        admin_app,
        tenant_id=tenant_id,
        session_id=session_id,
        turn_id=turn_id,
        release_id=release_id,
    )
    generator, provider = _generator(admin_app, {"最近7天订单量": sql})
    await _drain(generator, ctx)
    assert provider.executor.calls == 0
    row = await _row(admin_app, turn_id)
    assert row.status == "blocked"
    assert row.draft_sql == sql
    assert row.details["rule"]


async def _deleted_datasource(app: Any, tenant_id: uuid.UUID) -> uuid.UUID:
    """Create and delete a datasource, returning the now-dangling id."""
    async with app.state.session_factory() as session:
        datasource = Datasource(
            tenant_id=tenant_id,
            code=f"stale-{uuid.uuid4().hex[:10]}",
            name="deleted after publish",
            dialect="pg",
            host="localhost",
            port=5433,
            database_name="smq",
            username="smq",
            secret_ref="env:SMQ_TEST_AUDIT_SECRET",
        )
        session.add(datasource)
        await session.flush()
        datasource_id = datasource.id
        await session.delete(datasource)
        await session.commit()
    return datasource_id


async def _live_datasource(app: Any, tenant_id: uuid.UUID) -> uuid.UUID:
    async with app.state.session_factory() as session:
        datasource = Datasource(
            tenant_id=tenant_id,
            code=f"live-{uuid.uuid4().hex[:10]}",
            name="deleted after prepare",
            dialect="pg",
            host="localhost",
            port=5433,
            database_name="smq",
            username="smq",
            secret_ref="env:SMQ_TEST_AUDIT_SECRET",
        )
        session.add(datasource)
        await session.commit()
        return datasource.id


async def _delete_datasource(app: Any, datasource_id: uuid.UUID) -> None:
    async with app.state.session_factory() as session:
        datasource = await session.get(Datasource, datasource_id)
        assert datasource is not None
        await session.delete(datasource)
        await session.commit()


@pytest.mark.parametrize(
    ("audit_status", "turn_status", "error_code"),
    [
        ("blocked", "error", "SMQ-DP-006"),
        ("ok", "done", None),
        ("failed", "error", "SMQ-DP-005"),
    ],
)
async def test_terminal_audit_nulls_deleted_refs_instead_of_rolling_back(
    admin_app: Any,
    audit_status: str,
    turn_status: str,
    error_code: str | None,
) -> None:
    """A snapshot reference deleted after publish must not abort the turn.

    Reproduces QA's probe: the generator captured the datasource id before the
    datasource was deleted, the terminal transaction then wrote that stale id
    and hit ``fk_dp_query_sql_datasource_id_cp_datasource``. The turn rolled
    back to ``pending`` with no audit row. The terminal writer must null the
    reference, annotate ``details.stale_refs`` and commit.
    """
    tenant_id, _session_id, turn_id, _release_id = await _seed_turn(admin_app)
    stale_datasource_id = await _deleted_datasource(admin_app, tenant_id)
    stale_release_id = uuid.uuid4()  # never existed (cp_release deleted/missing)

    recorder = SqlTurnRecorder(
        admin_app.state.session_factory,
        turn_id=turn_id,
        tenant_id=tenant_id,
        release_id=stale_release_id,
        perm_fp="fp-snapshot-1",
        roles=("analyst",),
        persist_now=False,
    )
    await recorder.finish(
        status=audit_status,
        draft_sql="SELECT count(*) AS v FROM orders",
        rewritten_sql=None if audit_status == "blocked" else "SELECT count(*) FROM orders",
        datasource_id=stale_datasource_id,
        error_code=error_code,
        details={"reason": f"{audit_status}_path"},
    )

    await finish_turn(
        admin_app.state.session_factory,
        turn_id,
        status=turn_status,
        error_code=error_code,
        event_names=[],
        sql_record=recorder.snapshot(),
    )

    row = await _row(admin_app, turn_id)
    assert row.status == audit_status
    assert row.datasource_id is None
    assert row.release_id is None
    assert row.details["reason"] == f"{audit_status}_path"
    assert row.details["stale_refs"] == {
        "datasource_id": str(stale_datasource_id),
        "release_id": str(stale_release_id),
    }

    async with admin_app.state.session_factory() as session:
        turn = await session.get(QueryTurn, turn_id)
    assert turn is not None and turn.status == turn_status


async def test_done_turn_without_generator_record_still_gets_audit_row(admin_app: Any) -> None:
    """Defensive fallback: a done turn may never have zero audit rows."""
    _tenant_id, _session_id, turn_id, _release_id = await _seed_turn(admin_app)

    await finish_turn(
        admin_app.state.session_factory,
        turn_id,
        status="done",
        event_names=[],
        sql_record=None,
    )

    row = await _row(admin_app, turn_id)
    assert row.status == "ok"
    assert row.details["reason"] == "missing_generator_record"
    assert row.details["turn_status"] == "done"

    async with admin_app.state.session_factory() as session:
        turn = await session.get(QueryTurn, turn_id)
    assert turn is not None and turn.status == "done"


@pytest.mark.parametrize("status", ["ok", "failed"])
async def test_executed_paths_keep_stale_datasource_annotation(admin_app: Any, status: str) -> None:
    """``finish`` must merge details, not replace what ``prepare`` recorded.

    The datasource exists when ``prepare`` writes the in-flight row (its stale
    release is already annotated), then is deleted before ``finish``. The final
    row must keep the release annotation and add the datasource one.
    """
    tenant_id, _session_id, turn_id, _release_id = await _seed_turn(admin_app)
    datasource_id = await _live_datasource(admin_app, tenant_id)
    stale_release_id = uuid.uuid4()

    recorder = SqlTurnRecorder(
        admin_app.state.session_factory,
        turn_id=turn_id,
        tenant_id=tenant_id,
        release_id=stale_release_id,
        perm_fp="fp-snapshot-1",
        roles=("analyst",),
        persist_now=True,
    )
    await recorder.prepare(
        draft_sql="SELECT count(*) AS v FROM orders",
        rewritten_sql="SELECT count(*) FROM orders",
        dialect="postgresql",
        datasource_id=datasource_id,
        attempt=1,
    )
    await _delete_datasource(admin_app, datasource_id)
    await recorder.finish(
        status=status,
        duration_ms=5,
        row_count=1,
        error_code="SMQ-DP-005" if status == "failed" else None,
        details={"reason": f"executed_{status}"},
    )

    row = await _row(admin_app, turn_id)
    assert row.status == status
    assert row.datasource_id is None
    assert row.release_id is None
    assert row.details["reason"] == f"executed_{status}"
    assert row.details["attempt"] == 1
    assert row.details["stale_refs"] == {
        "datasource_id": str(datasource_id),
        "release_id": str(stale_release_id),
    }


async def test_upsert_merges_details_json_instead_of_replacing(admin_app: Any) -> None:
    """The single writer merges details too: later writers cannot erase keys."""
    tenant_id, _session_id, turn_id, _release_id = await _seed_turn(admin_app)
    first = SqlAuditRecord(
        status="running",
        details={"attempt": 1, "stale_refs": {"release_id": "gone"}},
    )
    second = SqlAuditRecord(status="ok", details={"reason": "executed"})

    async with admin_app.state.session_factory() as session:
        await upsert_sql_record(
            session,
            turn_id=turn_id,
            tenant_id=tenant_id,
            record=first,
            perm_fp="fp-1",
            roles=("analyst",),
        )
        await session.commit()
    async with admin_app.state.session_factory() as session:
        await upsert_sql_record(
            session,
            turn_id=turn_id,
            tenant_id=tenant_id,
            record=second,
            perm_fp="fp-2",
            roles=("analyst",),
        )
        await session.commit()

    row = await _row(admin_app, turn_id)
    assert row.status == "ok"
    assert row.details == {
        "attempt": 1,
        "stale_refs": {"release_id": "gone"},
        "reason": "executed",
    }
