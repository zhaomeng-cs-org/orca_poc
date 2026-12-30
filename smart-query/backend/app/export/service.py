"""Export request validation, task persistence and the 20-second sync path."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.exceptions import ApplicationError

from app.core.errors import AppError, ErrorCode, NotFoundError
from app.core.logging import get_logger
from app.core.rbac import Principal
from app.export import activities
from app.export.activities import ExportDependencies, ExportPrincipal, guard_identity
from app.models.query import ExportTask, QuerySession, QuerySql, QueryTurn
from app.models.semantic import Release
from app.query.execution import ensure_snapshot_queryable
from app.schemas.export import ExportCreate
from app.services.audit import record_audit
from app.sqlguard.guard import Dialect

logger = get_logger(__name__)

# Hard ceiling for the synchronous HTTP path. Deliberately a module constant,
# not a Settings field: it must stay below the gateway's proxy_read_timeout
# (Nginx 60s), and an operator must not be able to raise it into SSE-hang
# territory by editing env/config. Everything slower becomes a workflow.
SYNC_EXECUTION_HARD_TIMEOUT_SECONDS = 20
#: ``policy_diff`` is a debugging aid, not a copy of the statement. Bound each
#: SQL side so one enormous statement cannot bloat the task row or the API.
POLICY_DIFF_SQL_MAX_BYTES = 4096


def normalize_dialect(value: str | None) -> Dialect:
    return "doris" if value == "doris" else "pg"


@dataclass(slots=True)
class PreparedExport:
    turn: QueryTurn
    query_session: QuerySession
    release_snapshot: dict[str, Any]
    dialect: Dialect
    sql_ir_hash: str
    #: The turn's draft SQL; activities re-guard this, never client input.
    source_sql: str
    #: Server-resolved rewritten SQL (what will be paged out).
    guarded_sql: str
    #: Release the audited statement was produced against.
    release_id: uuid.UUID | None
    #: The current safety layer rewrote the draft to something different from
    #: the turn's audited ``rewritten_sql`` (export still proceeds).
    re_guarded: bool
    #: Structured before/after diff when ``re_guarded`` is true.
    policy_diff: dict[str, Any] | None


def _normalize_sql(sql: str) -> str:
    return " ".join(sql.split())


def _truncate_sql(sql: str) -> tuple[str, bool]:
    encoded = sql.encode("utf-8")
    if len(encoded) <= POLICY_DIFF_SQL_MAX_BYTES:
        return sql, False
    # Cut on a UTF-8 boundary; the caller only needs a readable prefix.
    return encoded[:POLICY_DIFF_SQL_MAX_BYTES].decode("utf-8", "ignore"), True


def _policy_diff(
    before_sql: str, after_sql: str, applied_policies: list[dict[str, Any]]
) -> dict[str, Any]:
    """Structured, bounded explanation of a re-guard (never a rejection)."""
    before, before_truncated = _truncate_sql(before_sql)
    after, after_truncated = _truncate_sql(after_sql)
    return {
        "reason": "current_snapshot_rewrite",
        "before_sql": before,
        "after_sql": after,
        "truncated": before_truncated or after_truncated,
        "applied_policies": applied_policies,
        "token_diff": list(
            difflib.unified_diff(
                before.split(),
                after.split(),
                fromfile="audited",
                tofile="export",
                lineterm="",
            )
        ),
        "note": (
            "Export executes the re-guarded statement; per-page SQL is recorded "
            "in dp_export_sql. before_sql/after_sql are capped at 4 KiB each."
        ),
    }


async def _load_own_turn(
    session: AsyncSession, principal: Principal, turn_id: uuid.UUID
) -> tuple[QueryTurn, QuerySession]:
    row = await session.execute(
        select(QueryTurn, QuerySession)
        .join(QuerySession, QuerySession.id == QueryTurn.session_id)
        .where(
            QueryTurn.id == turn_id,
            QueryTurn.tenant_id == principal.tenant_id,
            QuerySession.user_id == principal.user_id,
        )
    )
    found = row.first()
    if found is None:
        # Another user's turn is indistinguishable from a missing one.
        raise NotFoundError("Turn not found", details={"reason": "turn_not_found"})
    turn, query_session = found
    return turn, query_session


async def prepare_export(
    session: AsyncSession, principal: Principal, payload: ExportCreate
) -> PreparedExport:
    """Resolve the turn's audited SQL and re-run the safety layer.

    The client only supplies ``turn_id``. Nothing from the request body can
    influence the statement: it comes from ``dp_query_sql`` and is re-guarded
    against the current snapshot before a task row exists.
    """
    turn, query_session = await _load_own_turn(session, principal, payload.turn_id)
    sql_row = await session.scalar(
        select(QuerySql).where(
            QuerySql.turn_id == turn.id,
            QuerySql.tenant_id == principal.tenant_id,
        )
    )
    if sql_row is None:
        raise NotFoundError(
            "Turn has no audited SQL record",
            details={"reason": "sql_record_not_found"},
        )
    if turn.status != "done" or sql_row.status != "ok":
        raise AppError(
            "Only a successfully answered turn can be exported",
            code=ErrorCode.VALIDATION_FAILED,
            http_status=422,
            details={
                "reason": "turn_not_exportable",
                "turn_status": turn.status,
                "sql_status": sql_row.status,
            },
        )
    if not sql_row.draft_sql or not sql_row.rewritten_sql:
        raise AppError(
            "The turn has no server-resolved SQL to export",
            code=ErrorCode.VALIDATION_FAILED,
            http_status=422,
            details={"reason": "export_sql_missing"},
        )

    release_snapshot: dict[str, Any] = {}
    if sql_row.release_id is not None:
        snapshot = await session.scalar(
            select(Release.snapshot).where(
                Release.tenant_id == principal.tenant_id,
                Release.release_id == sql_row.release_id,
            )
        )
        release_snapshot = dict(snapshot or {})
    # Refuse an unavailable release datasource before any ExportTask/audit row
    # exists (the activities also re-check, but that path has already persisted
    # a pending task and, in Temporal mode, would leave it failed).
    await ensure_snapshot_queryable(session, release_snapshot)
    dialect = normalize_dialect(sql_row.dialect)
    # Re-run the IR safety layer for the *current* snapshot/permissions; the
    # digest is what every activity re-verifies before executing.
    guarded, digest = guard_identity(
        sql_row.draft_sql,
        dialect,
        release_snapshot,
        ExportPrincipal(tenant_id=principal.tenant_id),
    )
    re_guarded = _normalize_sql(guarded.sql) != _normalize_sql(sql_row.rewritten_sql)
    policy_diff = (
        _policy_diff(sql_row.rewritten_sql, guarded.sql, guarded.applied_policies)
        if re_guarded
        else None
    )
    return PreparedExport(
        turn=turn,
        query_session=query_session,
        release_snapshot=release_snapshot,
        dialect=dialect,
        sql_ir_hash=digest,
        source_sql=sql_row.draft_sql,
        # Exactly what the turn ran (audit copy); activities re-guard source_sql.
        guarded_sql=sql_row.rewritten_sql,
        release_id=sql_row.release_id or query_session.release_id,
        re_guarded=re_guarded,
        policy_diff=policy_diff,
    )


async def create_task(
    session: AsyncSession,
    principal: Principal,
    payload: ExportCreate,
    prepared: PreparedExport,
) -> ExportTask:
    task = ExportTask(
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        session_id=prepared.query_session.id,
        turn_id=prepared.turn.id,
        release_id=prepared.release_id,
        status="pending",
        format=payload.format,
        page_size=payload.page_size,
        guarded_sql=prepared.guarded_sql,
        source_sql=prepared.source_sql,
        sql_ir_hash=prepared.sql_ir_hash,
        dialect=prepared.dialect,
        re_guarded=prepared.re_guarded,
        policy_diff=prepared.policy_diff,
    )
    session.add(task)
    # Audit shares the business transaction (never via MQ).
    record_audit(
        session,
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        session_id=prepared.query_session.id,
        turn_id=prepared.turn.id,
        action="query.export.requested",
        resource_type="export",
        resource_id=str(task.id),
        detail={"format": payload.format, "page_size": payload.page_size},
    )
    await session.commit()
    await session.refresh(task)
    return task


async def get_task(session: AsyncSession, principal: Principal, task_id: uuid.UUID) -> ExportTask:
    task = await session.scalar(
        select(ExportTask).where(
            ExportTask.id == task_id,
            ExportTask.tenant_id == principal.tenant_id,
            ExportTask.user_id == principal.user_id,
        )
    )
    if task is None:
        # Someone else's task is a 404, never a 403 (no existence leak).
        raise NotFoundError("Export task not found", details={"reason": "export_not_found"})
    return task


@dataclass(slots=True)
class InlineOutcome:
    completed: bool
    result: dict[str, Any] | None = None
    error: Exception | None = None


async def run_export_inline(
    deps: ExportDependencies,
    *,
    task_id: uuid.UUID,
    page_size: int,
    timeout_seconds: float | None = None,
) -> InlineOutcome:
    """Run the workflow's activities in-process under a hard 20s ceiling.

    Returns ``completed`` with the finalize result, ``error`` when a
    non-retryable activity failed (already marked failed), or neither when the
    caller must hand the job to Temporal (timeout or a transient error).
    """
    activities.configure(deps)
    payload: dict[str, Any] = {"task_id": str(task_id)}

    async def _run() -> dict[str, Any]:
        plan = await activities.plan_pages(payload)
        pages_total = int(plan.get("pages_total") or 0)
        for page_no in range(1, pages_total + 1):
            page = await activities.fetch_page(
                {**payload, "page_no": page_no, "page_size": page_size}
            )
            await activities.write_csv_chunk(
                {
                    **payload,
                    "page_no": page_no,
                    "columns": page.get("columns") or [],
                    "rows": page.get("rows") or [],
                }
            )
        return await activities.finalize(payload)

    timeout = SYNC_EXECUTION_HARD_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    runner = asyncio.create_task(_run())
    try:
        async with asyncio.timeout(timeout):
            result = await runner
        return InlineOutcome(completed=True, result=result)
    except TimeoutError:
        runner.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await runner
        logger.info("export_sync_timeout_handoff", task_id=str(task_id))
        return InlineOutcome(completed=False)
    except ApplicationError as exc:
        if exc.non_retryable:
            await activities.mark_failed(
                {
                    "task_id": str(task_id),
                    "error_code": str(exc.type or ErrorCode.INTERNAL_ERROR),
                    "error_message": exc.message,
                }
            )
            return InlineOutcome(completed=False, error=exc)
        logger.warning(
            "export_sync_transient_failure_handoff",
            task_id=str(task_id),
            error_type=str(exc.type),
        )
        return InlineOutcome(completed=False)


_HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.PERMISSIONS_CHANGED: status.HTTP_401_UNAUTHORIZED,
    ErrorCode.PERMISSION_DENIED: status.HTTP_403_FORBIDDEN,
    ErrorCode.SQL_VALIDATION_FAILED: status.HTTP_400_BAD_REQUEST,
    ErrorCode.SQL_FORBIDDEN: status.HTTP_403_FORBIDDEN,
    ErrorCode.VALIDATION_FAILED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ErrorCode.RELEASE_NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ErrorCode.SQL_EXECUTION_FAILED: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


def to_app_error(exc: BaseException) -> AppError:
    """Map a Temporal ApplicationError back onto the API envelope."""
    code_text = str(getattr(exc, "type", "") or "")
    try:
        code = ErrorCode(code_text)
    except ValueError:
        code = ErrorCode.SQL_EXECUTION_FAILED
    message = str(getattr(exc, "message", None) or exc)
    # Preserve the activity's own reason (e.g. datasource_unverified) instead of
    # flattening every failure to export_failed: the query plane already tells
    # clients which reason is actionable, and exports must not lose it.
    details: dict[str, Any] = {"reason": "export_failed"}
    raw_details = getattr(exc, "details", None)
    if isinstance(raw_details, (tuple, list)) and raw_details:
        first = raw_details[0]
        if isinstance(first, dict):
            reason = first.get("reason")
            if isinstance(reason, str) and reason:
                details["reason"] = reason
    return AppError(
        message,
        code=code,
        details=details,
        http_status=_HTTP_STATUS.get(code, status.HTTP_500_INTERNAL_SERVER_ERROR),
    )


__all__ = [
    "SYNC_EXECUTION_HARD_TIMEOUT_SECONDS",
    "InlineOutcome",
    "PreparedExport",
    "create_task",
    "get_task",
    "prepare_export",
    "run_export_inline",
    "to_app_error",
]
