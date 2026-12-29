"""Temporal activities for :class:`ExportQueryWorkflow`.

Every activity that touches SQL goes through ``execute_guarded_sql``; every
page re-checks the *current* user permissions from the RBAC tables (not the
permission snapshot captured when the turn ran). Activities are idempotent:

* part objects are keyed by ``(task, turn, page_no)`` and overwritten on retry;
* ``pages_done`` only moves forward and ``bytes`` is a ``head``-derived delta;
* ``finalize`` returns early when the final object already exists.

Non-retryable failures (permission revoked, invalid SQL, unsafe wrapper) are
raised as ``ApplicationError(non_retryable=True)`` with the stable SMQ code in
``type``; transient failures (DB/storage timeouts) stay retryable.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.exceptions import ApplicationError

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.logging import get_logger
from app.core.rbac import ACTIVE_STATUS, load_principal_snapshot
from app.export.csv import compose_final, format_cell, render_page
from app.export.storage import ObjectStorage, StorageError, export_object_key, part_key
from app.models.query import ExportTask
from app.models.semantic import Release
from app.query.execution import DatasourceExecutorProvider, ExecutorProvider
from app.services.audit import record_audit
from app.sqlguard.guard import Dialect, guard_sql
from app.sqlguard.snapshot import GuardPrincipal, Snapshot

EXPORT_PERMISSION = "query:export"
COUNT_WRAPPER = "WITH __smq_export AS ({sql}) SELECT COUNT(*) AS __smq_count FROM __smq_export"
PAGE_WRAPPER = "WITH __smq_export_page AS ({sql}) SELECT * FROM __smq_export_page"
# Temporal's default payload limit is ~2MB; keep a safety margin and fail the
# job with an actionable message instead of an opaque conversion error.
MAX_PAGE_PAYLOAD_BYTES = 1_500_000


@dataclass(slots=True)
class ExportPrincipal:
    """Concrete stand-in for the guard's structural ``GuardPrincipal`` protocol."""

    tenant_id: uuid.UUID


@dataclass(slots=True)
class ExportDependencies:
    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    storage: ObjectStorage
    executor_provider: ExecutorProvider | None = None

    def provider(self) -> ExecutorProvider:
        if self.executor_provider is None:
            self.executor_provider = DatasourceExecutorProvider(self.session_factory, self.settings)
        return self.executor_provider


logger = get_logger(__name__)

_deps: ExportDependencies | None = None


def configure(deps: ExportDependencies) -> None:
    """Wire worker (or test) dependencies; called once before activities run."""
    global _deps
    _deps = deps


def configured() -> ExportDependencies:
    if _deps is None:
        raise RuntimeError("export activities are not configured")
    return _deps


# ---------------------------------------------------------------------------
# error mapping
# ---------------------------------------------------------------------------


def _app_error(exc: AppError, *, non_retryable: bool = True) -> ApplicationError:
    details: dict[str, Any] = {
        "code": str(exc.code),
        "message": exc.message,
        "reason": exc.details.get("reason"),
    }
    return ApplicationError(
        exc.message,
        details,
        non_retryable=non_retryable,
        type=str(exc.code),
    )


def _retryable(
    message: str, *, code: str = str(ErrorCode.SQL_EXECUTION_FAILED)
) -> ApplicationError:
    return ApplicationError(message, non_retryable=False, type=code)


def _permission_revoked(reason: str) -> ApplicationError:
    # Existing catalogue: permissions changed / refresh required. No new code.
    return ApplicationError(
        "Export stopped: the user no longer has query:export",
        {"code": str(ErrorCode.PERMISSIONS_CHANGED), "reason": reason},
        non_retryable=True,
        type=str(ErrorCode.PERMISSIONS_CHANGED),
    )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


async def _load_task(
    session_factory: async_sessionmaker[AsyncSession],
    task_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> ExportTask:
    async with session_factory() as session:
        stmt = select(ExportTask).where(ExportTask.id == task_id)
        if for_update:
            stmt = stmt.with_for_update()
        task = await session.scalar(stmt)
        if task is None:
            raise _app_error(
                AppError(
                    "Export task not found",
                    code=ErrorCode.NOT_FOUND,
                    details={"reason": "export_not_found"},
                )
            )
        return task


async def _recheck_permission(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_id: uuid.UUID,
    tenant_id: uuid.UUID,
    moment: str,
) -> None:
    """Reload the principal from RBAC tables; redis cache is deliberately skipped."""
    async with session_factory() as session:
        snapshot = await load_principal_snapshot(session, user_id)
    if (
        snapshot is None
        or snapshot.tenant_id != tenant_id
        or snapshot.status != ACTIVE_STATUS
        or not (snapshot.is_superuser or EXPORT_PERMISSION in snapshot.permissions)
    ):
        logger.warning(
            "export_permission_recheck_failed",
            user_id=str(user_id),
            moment=moment,
        )
        raise _permission_revoked(f"{EXPORT_PERMISSION}_revoked")


def guarded_identity(
    sql: str,
    dialect: Dialect,
    snapshot: Snapshot | dict[str, Any],
    principal: GuardPrincipal,
) -> tuple[str, list[Any], str]:
    """Stable fingerprint of the guarded statement (sql + bound params)."""
    guarded = guard_sql(sql, dialect, snapshot, principal)
    material = json.dumps(
        {"sql": guarded.sql, "params": guarded.params}, sort_keys=True, default=str
    ).encode("utf-8")
    return guarded.sql, guarded.params, hashlib.sha256(material).hexdigest()


async def _load_release_snapshot(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: uuid.UUID,
    release_id: uuid.UUID | None,
) -> dict[str, Any]:
    if release_id is None:
        return {}
    async with session_factory() as session:
        snapshot = await session.scalar(
            select(Release.snapshot).where(
                Release.tenant_id == tenant_id, Release.release_id == release_id
            )
        )
    if snapshot is None:
        raise _app_error(
            AppError(
                "Export release is no longer available",
                code=ErrorCode.RELEASE_NOT_FOUND,
                details={"reason": "release_not_found"},
            )
        )
    return dict(snapshot)


def _dialect(task: ExportTask) -> Dialect:
    return "pg" if task.dialect in {"pg", "postgres", "postgresql"} else "doris"


def _guard_principal(task: ExportTask) -> ExportPrincipal:
    return ExportPrincipal(tenant_id=task.tenant_id)


async def _verify_identity(
    *,
    task: ExportTask,
    snapshot: dict[str, Any],
) -> None:
    try:
        _, _, digest = guarded_identity(
            task.source_sql, _dialect(task), snapshot, _guard_principal(task)
        )
    except AppError as exc:
        raise _app_error(exc) from exc
    if digest != task.sql_ir_hash:
        raise _app_error(
            AppError(
                "Export SQL or the release snapshot changed after the task was created",
                code=ErrorCode.SQL_VALIDATION_FAILED,
                details={"reason": "sql_ir_hash_mismatch"},
            )
        )


async def _execute_wrapper(
    deps: ExportDependencies,
    *,
    task: ExportTask,
    snapshot: dict[str, Any],
    wrapper: str,
    row_limit: int,
    offset: int | None,
) -> Any:
    from app.sqlguard.execute import execute_guarded_sql

    provider = deps.provider()
    executor = None
    try:
        executor = await provider.open(snapshot)
        return await execute_guarded_sql(
            snapshot,
            _guard_principal(task),
            wrapper,
            _dialect(task),
            executor=executor,
            row_limit=row_limit,
            offset=offset or 0,
            statement_timeout_seconds=deps.settings.datasource_command_timeout_seconds,
        )
    except AppError as exc:
        raise _app_error(exc) from exc
    except SQLAlchemyError as exc:
        raise _retryable(f"Database error during export: {type(exc).__name__}") from exc
    except TimeoutError as exc:
        raise _retryable("Export query timed out", code=str(ErrorCode.DATASOURCE_TIMEOUT)) from exc
    finally:
        if executor is not None:
            await provider.close(executor)


def _payload_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))


# ---------------------------------------------------------------------------
# activities
# ---------------------------------------------------------------------------


@activity.defn(name="plan_pages")
async def plan_pages(payload: dict[str, Any]) -> dict[str, Any]:
    deps = configured()
    task_id = uuid.UUID(payload["task_id"])
    task = await _load_task(deps.session_factory, task_id)
    await _recheck_permission(
        deps.session_factory,
        user_id=task.user_id,
        tenant_id=task.tenant_id,
        moment="start",
    )
    snapshot = await _load_release_snapshot(
        deps.session_factory, tenant_id=task.tenant_id, release_id=task.release_id
    )
    await _verify_identity(task=task, snapshot=snapshot)

    count_wrapper = COUNT_WRAPPER.format(sql=task.source_sql)
    execution = await _execute_wrapper(
        deps,
        task=task,
        snapshot=snapshot,
        wrapper=count_wrapper,
        row_limit=1,
        offset=None,
    )
    try:
        total = int(execution.rows[0].get("__smq_count") or 0)
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise _app_error(
            AppError(
                "Export row count could not be read",
                code=ErrorCode.SQL_EXECUTION_FAILED,
                details={"reason": "count_unreadable"},
            )
        ) from exc

    if total > deps.settings.export_max_rows:
        raise _app_error(
            AppError(
                f"Export would return more than {deps.settings.export_max_rows} rows",
                code=ErrorCode.SQL_VALIDATION_FAILED,
                details={
                    "reason": "export_row_limit_exceeded",
                    "max_rows": deps.settings.export_max_rows,
                    "row_count": total,
                },
            )
        )
    pages_total = math.ceil(total / task.page_size) if total else 0

    async with deps.session_factory() as session:
        row = await session.get(ExportTask, task_id, with_for_update=True)
        if row is None:
            raise _app_error(
                AppError(
                    "Export task disappeared",
                    code=ErrorCode.NOT_FOUND,
                    details={"reason": "export_not_found"},
                )
            )
        row.status = "running"
        row.pages_total = pages_total
        row.pages_done = 0
        row.bytes = 0
        row.error_code = None
        row.error_message = None
        await session.commit()
    return {"pages_total": pages_total, "row_count": total, "page_size": task.page_size}


@activity.defn(name="fetch_page")
async def fetch_page(payload: dict[str, Any]) -> dict[str, Any]:
    deps = configured()
    task_id = uuid.UUID(payload["task_id"])
    page_no = int(payload["page_no"])
    if page_no < 1:
        raise _app_error(
            AppError(
                "Invalid export page number",
                code=ErrorCode.VALIDATION_FAILED,
                details={"reason": "invalid_page_no"},
            )
        )
    task = await _load_task(deps.session_factory, task_id)
    # Two-moment recheck: start is checked by plan_pages, every page is
    # checked here against the current RBAC rows.
    await _recheck_permission(
        deps.session_factory,
        user_id=task.user_id,
        tenant_id=task.tenant_id,
        moment=f"page:{page_no}",
    )
    snapshot = await _load_release_snapshot(
        deps.session_factory, tenant_id=task.tenant_id, release_id=task.release_id
    )
    await _verify_identity(task=task, snapshot=snapshot)

    offset = (page_no - 1) * task.page_size
    page_wrapper = PAGE_WRAPPER.format(sql=task.source_sql)
    execution = await _execute_wrapper(
        deps,
        task=task,
        snapshot=snapshot,
        wrapper=page_wrapper,
        row_limit=task.page_size,
        offset=offset,
    )
    columns = [str(column) for column in execution.columns]
    rows = [[format_cell(row.get(column)) for column in columns] for row in execution.rows]
    result = {
        "page_no": page_no,
        "columns": columns,
        "rows": rows,
        "row_count": len(rows),
    }
    if _payload_size(result) > MAX_PAGE_PAYLOAD_BYTES:
        raise _app_error(
            AppError(
                "One export page exceeds the workflow payload limit; "
                "retry with a smaller page_size",
                code=ErrorCode.VALIDATION_FAILED,
                details={"reason": "export_page_too_large"},
            )
        )
    return result


@activity.defn(name="write_csv_chunk")
async def write_csv_chunk(payload: dict[str, Any]) -> dict[str, Any]:
    deps = configured()
    task_id = uuid.UUID(payload["task_id"])
    page_no = int(payload["page_no"])
    task = await _load_task(deps.session_factory, task_id)
    final_key = task.object_key or export_object_key(tenant_id=task.tenant_id, export_id=task.id)
    key = part_key(final_key, task.turn_id or task.id, page_no)
    data = render_page(
        [str(column) for column in payload.get("columns") or []],
        [
            dict(zip(payload.get("columns") or [], row, strict=False))
            for row in payload.get("rows") or []
        ],
        header=page_no == 1,
    )
    existing = await deps.storage.head(key)
    try:
        await deps.storage.put(key, data)
    except StorageError as exc:
        raise _retryable(f"Object storage write failed: {exc.operation}") from exc

    delta = len(data) - (existing.size if existing is not None else 0)
    async with deps.session_factory() as session:
        row = await session.get(ExportTask, task_id, with_for_update=True)
        if row is None:
            raise _app_error(
                AppError(
                    "Export task disappeared",
                    code=ErrorCode.NOT_FOUND,
                    details={"reason": "export_not_found"},
                )
            )
        row.object_key = final_key
        row.pages_done = max(row.pages_done, page_no)
        row.bytes = max(0, row.bytes + delta)
        await session.commit()
    return {"key": key, "bytes": len(data), "rows": len(payload.get("rows") or [])}


@activity.defn(name="finalize")
async def finalize(payload: dict[str, Any]) -> dict[str, Any]:
    deps = configured()
    task_id = uuid.UUID(payload["task_id"])
    task = await _load_task(deps.session_factory, task_id)
    final_key = task.object_key or export_object_key(tenant_id=task.tenant_id, export_id=task.id)
    existing = await deps.storage.head(final_key)
    if existing is not None:
        await _mark_succeeded(deps, task_id, final_key, existing.size)
        return {"object_key": final_key, "bytes": existing.size, "reused": True}

    pages_total = task.pages_total or 0
    # A zero-row result still produces a valid (BOM-only) CSV object.
    parts: list[bytes] = []
    for page_no in range(1, pages_total + 1):
        key = part_key(final_key, task.turn_id or task.id, page_no)
        try:
            parts.append(await deps.storage.get(key))
        except StorageError as exc:
            raise _retryable(f"Export part is not readable yet: page {page_no}") from exc

    data = compose_final(parts)
    with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as buffer:
        buffer.write(data)
        buffer.seek(0)
        try:
            await deps.storage.put_file(final_key, buffer)
        except StorageError as exc:
            raise _retryable(f"Object storage finalize failed: {exc.operation}") from exc

    for page_no in range(1, pages_total + 1):
        key = part_key(final_key, task.turn_id or task.id, page_no)
        try:
            await deps.storage.delete(key)
        except StorageError:
            logger.warning("export_part_delete_failed", key=key)

    await _mark_succeeded(deps, task_id, final_key, len(data))
    return {"object_key": final_key, "bytes": len(data), "reused": False}


async def _mark_succeeded(
    deps: ExportDependencies, task_id: uuid.UUID, key: str, size: int
) -> None:
    async with deps.session_factory() as session:
        row = await session.get(ExportTask, task_id, with_for_update=True)
        if row is None:
            return
        row.status = "succeeded"
        row.object_key = key
        row.bytes = size
        row.pages_done = row.pages_total or row.pages_done
        row.error_code = None
        row.error_message = None
        record_audit(
            session,
            tenant_id=row.tenant_id,
            user_id=row.user_id,
            session_id=row.session_id,
            turn_id=row.turn_id,
            action="query.export.completed",
            resource_type="export",
            resource_id=str(row.id),
            detail={"bytes": size, "pages": row.pages_total},
        )
        await session.commit()


@activity.defn(name="mark_failed")
async def mark_failed(payload: dict[str, Any]) -> None:
    deps = configured()
    task_id = uuid.UUID(payload["task_id"])
    async with deps.session_factory() as session:
        row = await session.get(ExportTask, task_id, with_for_update=True)
        if row is None:
            return
        if row.status == "succeeded":
            return
        row.status = "failed"
        row.error_code = str(payload.get("error_code") or ErrorCode.INTERNAL_ERROR)
        row.error_message = str(payload.get("error_message") or "Export failed")[:2000]
        record_audit(
            session,
            tenant_id=row.tenant_id,
            user_id=row.user_id,
            session_id=row.session_id,
            turn_id=row.turn_id,
            action="query.export.failed",
            status="failed",
            resource_type="export",
            resource_id=str(row.id),
            detail={"error_code": row.error_code},
        )
        await session.commit()


ACTIVITIES = [plan_pages, fetch_page, write_csv_chunk, finalize, mark_failed]

__all__ = [
    "ACTIVITIES",
    "COUNT_WRAPPER",
    "EXPORT_PERMISSION",
    "MAX_PAGE_PAYLOAD_BYTES",
    "PAGE_WRAPPER",
    "ExportDependencies",
    "ExportPrincipal",
    "configure",
    "configured",
    "fetch_page",
    "finalize",
    "guarded_identity",
    "load_principal_snapshot",
    "mark_failed",
    "plan_pages",
    "write_csv_chunk",
]
