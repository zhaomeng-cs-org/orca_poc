"""Release drafts, publish gating, activation and rollback."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import get_session
from app.core.rbac import Principal, require_permission
from app.schemas.common import ERROR_RESPONSES
from app.schemas.release import (
    ActivationRead,
    ActivationTargetType,
    ReleaseCreate,
    ReleaseList,
    ReleasePublishRequest,
    ReleasePublishResult,
    ReleaseRead,
    ReleaseRollbackRequest,
    ReleaseRollbackResult,
    ReleaseStatus,
    ReleaseUpdate,
)
from app.services import release as service

router = APIRouter(prefix="/releases", tags=["releases"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("release:read"))]
PublishPrincipal = Annotated[Principal, Depends(require_permission("release:publish"))]
RollbackPrincipal = Annotated[Principal, Depends(require_permission("release:rollback"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("", response_model=ReleaseList, responses=ERROR_RESPONSES)
async def list_releases(
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    status_filter: Annotated[ReleaseStatus | None, Query(alias="status")] = None,
) -> ReleaseList:
    page = await service.list_releases(
        session, principal.tenant_id, limit=limit, offset=offset, status=status_filter
    )
    return ReleaseList(
        items=[ReleaseRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "",
    response_model=ReleaseRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_release(
    payload: ReleaseCreate,
    principal: PublishPrincipal,
    session: SessionDep,
) -> ReleaseRead:
    release = await service.create_release(session, principal.tenant_id, payload)
    return ReleaseRead.model_validate(release)


@router.get("/active", response_model=ActivationRead, responses=ERROR_RESPONSES)
async def get_active_release(
    principal: ReadPrincipal,
    session: SessionDep,
    target_type: ActivationTargetType = "tenant",
    target_key: str | None = None,
) -> ActivationRead:
    activation = await service.active_activation(
        session, principal.tenant_id, target_type, target_key
    )
    return ActivationRead.model_validate(activation)


@router.get("/{release_id}", response_model=ReleaseRead, responses=ERROR_RESPONSES)
async def get_release(
    release_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
) -> ReleaseRead:
    release = await service.get_release(session, principal.tenant_id, release_id)
    return ReleaseRead.model_validate(release)


@router.patch("/{release_id}", response_model=ReleaseRead, responses=ERROR_RESPONSES)
async def update_release(
    release_id: uuid.UUID,
    payload: ReleaseUpdate,
    principal: PublishPrincipal,
    session: SessionDep,
) -> ReleaseRead:
    release = await service.get_release(session, principal.tenant_id, release_id)
    release = await service.update_release(session, release, payload)
    return ReleaseRead.model_validate(release)


@router.delete("/{release_id}", status_code=status.HTTP_204_NO_CONTENT, responses=ERROR_RESPONSES)
async def delete_release(
    release_id: uuid.UUID,
    principal: PublishPrincipal,
    session: SessionDep,
) -> Response:
    release = await service.get_release(session, principal.tenant_id, release_id)
    await service.delete_release(session, release)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{release_id}/publish",
    response_model=ReleasePublishResult,
    responses=ERROR_RESPONSES,
)
async def publish_release(
    release_id: uuid.UUID,
    payload: ReleasePublishRequest,
    principal: PublishPrincipal,
    session: SessionDep,
    request: Request,
) -> ReleasePublishResult:
    release = await service.get_release(session, principal.tenant_id, release_id)
    settings: Settings = request.app.state.settings
    release, activation, warnings, gates = await service.publish_release(
        session,
        principal.tenant_id,
        release,
        payload,
        settings,
        actor_id=principal.user_id,
    )
    return ReleasePublishResult(
        release=ReleaseRead.model_validate(release),
        activation=ActivationRead.model_validate(activation),
        warnings=warnings,
        gates=gates,
    )


@router.post(
    "/{release_id}/rollback",
    response_model=ReleaseRollbackResult,
    responses=ERROR_RESPONSES,
)
async def rollback_release(
    release_id: uuid.UUID,
    payload: ReleaseRollbackRequest,
    principal: RollbackPrincipal,
    session: SessionDep,
) -> ReleaseRollbackResult:
    release = await service.get_release(session, principal.tenant_id, release_id)
    activations, skipped = await service.rollback_release(
        session,
        principal.tenant_id,
        release,
        payload,
        actor_id=principal.user_id,
    )
    return ReleaseRollbackResult(
        activations=[ActivationRead.model_validate(item) for item in activations],
        skipped=skipped,
    )
