"""Datasource registration CRUD, connectivity and read-only probes."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import Principal, require_permission
from app.datasources.base import ProbeResult
from app.schemas.common import ERROR_RESPONSES, ErrorEnvelope
from app.schemas.datasources import (
    DatasourceCreate,
    DatasourceList,
    DatasourceRead,
    DatasourceStatus,
    DatasourceTestRequest,
    DatasourceUpdate,
    Dialect,
    ProbeDetails,
    ProbeResponse,
    VerificationResponse,
)
from app.services import datasources as service

router = APIRouter(prefix="/datasources", tags=["datasources"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("datasource:read"))]
WritePrincipal = Annotated[Principal, Depends(require_permission("datasource:write"))]
TestPrincipal = Annotated[Principal, Depends(require_permission("datasource:test"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _probe_response(result: ProbeResult) -> ProbeResponse:
    return ProbeResponse(
        ok=result.ok,
        latency_ms=result.latency_ms,
        server_version=result.server_version,
        probe=ProbeDetails(**result.probe.as_dict()),
    )


@router.get("", response_model=DatasourceList, responses=ERROR_RESPONSES)
async def list_datasources(
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    dialect: Dialect | None = None,
    status_filter: Annotated[DatasourceStatus | None, Query(alias="status")] = None,
) -> DatasourceList:
    page = await service.list_datasources(
        session,
        principal.tenant_id,
        limit=limit,
        offset=offset,
        dialect=dialect,
        status=status_filter,
    )
    return DatasourceList(
        items=[DatasourceRead.from_datasource(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "",
    response_model=DatasourceRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_datasource(
    payload: DatasourceCreate,
    principal: WritePrincipal,
    session: SessionDep,
) -> DatasourceRead:
    datasource = await service.create_datasource(session, principal.tenant_id, payload.model_dump())
    return DatasourceRead.from_datasource(datasource)


@router.post(
    "/test",
    response_model=ProbeResponse,
    responses=ERROR_RESPONSES,
    summary="Probe an unsaved datasource configuration",
)
async def test_unsaved_datasource(
    payload: DatasourceTestRequest,
    request: Request,
    principal: TestPrincipal,
) -> ProbeResponse:
    result = await service.test_unsaved_datasource(payload, request.app.state.settings)
    return _probe_response(result)


@router.get("/{datasource_id}", response_model=DatasourceRead, responses=ERROR_RESPONSES)
async def get_datasource(
    datasource_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
) -> DatasourceRead:
    datasource = await service.get_datasource(session, principal.tenant_id, datasource_id)
    return DatasourceRead.from_datasource(datasource)


@router.patch(
    "/{datasource_id}",
    response_model=DatasourceRead,
    responses={
        **ERROR_RESPONSES,
        409: {
            "model": ErrorEnvelope,
            "description": (
                "修改 dialect 时，若该数据源已被任一 release 快照引用则拒绝"
                "（SMQ-DS-006，error.details.reason = datasource_referenced_by_release）"
            ),
        },
    },
)
async def update_datasource(
    datasource_id: uuid.UUID,
    payload: DatasourceUpdate,
    principal: WritePrincipal,
    session: SessionDep,
) -> DatasourceRead:
    datasource = await service.get_datasource(session, principal.tenant_id, datasource_id)
    changes = payload.model_dump(exclude_unset=True)
    if changes:
        datasource = await service.update_datasource(session, datasource, changes)
    return DatasourceRead.from_datasource(datasource)


@router.delete(
    "/{datasource_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERROR_RESPONSES,
)
async def delete_datasource(
    datasource_id: uuid.UUID,
    principal: WritePrincipal,
    session: SessionDep,
) -> Response:
    datasource = await service.get_datasource(session, principal.tenant_id, datasource_id)
    await service.delete_datasource(session, datasource)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{datasource_id}/test",
    response_model=ProbeResponse,
    responses=ERROR_RESPONSES,
    summary="Probe a saved datasource and record status/last_tested_at",
)
async def test_datasource(
    datasource_id: uuid.UUID,
    request: Request,
    principal: TestPrincipal,
    session: SessionDep,
) -> ProbeResponse:
    datasource = await service.get_datasource(session, principal.tenant_id, datasource_id)
    result = await service.test_datasource(session, datasource, request.app.state.settings)
    return _probe_response(result)


@router.post(
    "/{datasource_id}/verify",
    response_model=VerificationResponse,
    responses=ERROR_RESPONSES,
    summary="Run the full verification smoke suite (promotes to verified when all pass)",
)
async def verify_datasource(
    datasource_id: uuid.UUID,
    request: Request,
    principal: WritePrincipal,
    session: SessionDep,
) -> VerificationResponse:
    """Run every smoke check against the live target.

    Reuses the ``datasource:write`` permission point (no new permission code).
    A ``verified`` result makes the datasource query-available; any failed or
    skipped check keeps it ``unverified`` and records the failing keys. Credentials
    come from ``secret_ref`` and are never echoed.
    """
    datasource = await service.get_datasource(session, principal.tenant_id, datasource_id)
    return await service.verify_datasource(
        session,
        principal.tenant_id,
        principal.user_id,
        datasource,
        request.app.state.settings,
    )
