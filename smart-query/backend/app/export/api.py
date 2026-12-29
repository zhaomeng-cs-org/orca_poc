"""Export REST endpoints: create a CSV export and poll its progress."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import DependencyUnavailableError, ErrorCode
from app.core.rbac import Principal, require_permission
from app.export import activities
from app.export.activities import ExportDependencies
from app.export.gateway import TemporalGateway, system_capacity_error
from app.export.service import (
    create_task,
    get_task,
    prepare_export,
    run_export_inline,
    to_app_error,
)
from app.export.storage import StorageError
from app.models.query import ExportTask
from app.schemas.common import ERROR_RESPONSES
from app.schemas.export import ExportCreate, ExportLaunch, ExportProgress, ExportRead

router = APIRouter(prefix="/exports", tags=["query-exports"])

ExportPrincipal = Annotated[Principal, Depends(require_permission("query:export"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _export_deps(request: Request) -> ExportDependencies:
    deps: ExportDependencies | None = getattr(request.app.state, "export_deps", None)
    if deps is None:
        raise system_capacity_error("object_storage_not_configured")
    return deps


def _gateway(request: Request) -> TemporalGateway:
    gateway: TemporalGateway | None = getattr(request.app.state, "temporal_gateway", None)
    if gateway is None:
        raise system_capacity_error("temporal_unavailable")
    return gateway


async def _download_url(deps: ExportDependencies, task: ExportTask) -> str | None:
    if task.status != "succeeded" or not task.object_key:
        return None
    try:
        return await deps.storage.presign(task.object_key)
    except StorageError as exc:
        raise system_capacity_error("object_storage_unavailable") from exc


def _progress(task: ExportTask, *, download_url: str | None) -> ExportProgress:
    """Shared launch/list progress; the detail endpoint adds ``policy_diff``."""
    return ExportProgress(
        task_id=task.id,
        status=task.status,
        format=task.format,
        pages_done=task.pages_done,
        pages_total=task.pages_total,
        bytes=task.bytes,
        download_url=download_url,
        error_code=task.error_code,
        error_message=task.error_message,
        re_guarded=task.re_guarded,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


@router.post(
    "",
    response_model=ExportLaunch,
    status_code=status.HTTP_202_ACCEPTED,
    responses=ERROR_RESPONSES,
    summary="Export a turn's result to CSV (sync under 20s, otherwise a workflow)",
)
async def create_export(
    payload: ExportCreate,
    request: Request,
    principal: ExportPrincipal,
    session: SessionDep,
) -> ExportLaunch:
    deps = _export_deps(request)
    prepared = await prepare_export(session, principal, payload)
    task = await create_task(session, principal, payload, prepared)

    outcome = await run_export_inline(
        deps,
        task_id=task.id,
        page_size=task.page_size,
    )
    if outcome.completed:
        await session.refresh(task)
        return ExportLaunch(
            **_progress(task, download_url=await _download_url(deps, task)).model_dump(),
            workflow_id=None,
        )
    if outcome.error is not None:
        raise to_app_error(outcome.error) from outcome.error

    # Slower than the hard 20s cap (or transiently failed): no gray zone — the
    # whole job is handed to Temporal and the HTTP call returns 202.
    gateway = _gateway(request)
    workflow_payload = {
        "task_id": str(task.id),
        "turn_id": str(task.turn_id),
        "tenant_id": str(task.tenant_id),
        "user_id": str(task.user_id),
        "principal_snapshot": {
            "user_id": str(principal.user_id),
            "tenant_id": str(principal.tenant_id),
            "perm_fp": principal.perm_fp,
        },
        "sql_ir_hash": task.sql_ir_hash,
        "source_sql": task.source_sql,
        "guarded_sql": task.guarded_sql,
        "format": task.format,
        "page_size": task.page_size,
    }
    try:
        workflow_id = await gateway.start_export(task_id=task.id, payload=workflow_payload)
    except DependencyUnavailableError:
        await activities.mark_failed(
            {
                "task_id": str(task.id),
                "error_code": str(ErrorCode.DB_POOL_TIMEOUT),
                "error_message": "Export orchestration is temporarily unavailable",
            }
        )
        raise
    task.temporal_workflow_id = workflow_id
    await session.commit()
    await session.refresh(task)
    return ExportLaunch(
        **_progress(task, download_url=None).model_dump(),
        workflow_id=workflow_id,
    )


@router.get(
    "/{task_id}",
    response_model=ExportRead,
    responses=ERROR_RESPONSES,
    summary="Export progress; download_url is re-signed on every poll",
)
async def get_export(
    task_id: uuid.UUID,
    request: Request,
    principal: ExportPrincipal,
    session: SessionDep,
) -> ExportRead:
    deps = _export_deps(request)
    task = await get_task(session, principal, task_id)
    return ExportRead(
        **_progress(task, download_url=await _download_url(deps, task)).model_dump(),
        policy_diff=task.policy_diff,
    )


__all__ = ["router"]
