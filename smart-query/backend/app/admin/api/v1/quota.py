"""Quota policy CRUD and effective quota resolution."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import Principal, require_permission
from app.schemas.common import ERROR_RESPONSES
from app.schemas.quota import (
    EffectiveQuotaRead,
    QuotaPeriod,
    QuotaPolicyCreate,
    QuotaPolicyList,
    QuotaPolicyRead,
    QuotaPolicyUpdate,
    SubjectType,
)
from app.services import quota as service

router = APIRouter(prefix="/quota-policies", tags=["quota"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("quota:read"))]
WritePrincipal = Annotated[Principal, Depends(require_permission("quota:write"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("", response_model=QuotaPolicyList, responses=ERROR_RESPONSES)
async def list_quota_policies(
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    subject_type: SubjectType | None = None,
) -> QuotaPolicyList:
    page = await service.list_policies(
        session,
        principal.tenant_id,
        limit=limit,
        offset=offset,
        subject_type=subject_type,
    )
    return QuotaPolicyList(
        items=[QuotaPolicyRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "",
    response_model=QuotaPolicyRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_quota_policy(
    payload: QuotaPolicyCreate,
    principal: WritePrincipal,
    session: SessionDep,
) -> QuotaPolicyRead:
    policy = await service.create_policy(session, principal.tenant_id, payload)
    return QuotaPolicyRead.model_validate(policy)


@router.get("/effective", response_model=EffectiveQuotaRead, responses=ERROR_RESPONSES)
async def effective_quota(
    principal: ReadPrincipal,
    session: SessionDep,
    user_id: uuid.UUID | None = None,
    role_keys: Annotated[list[str] | None, Query()] = None,
    period: QuotaPeriod = "month",
) -> EffectiveQuotaRead:
    return await service.effective_quota(
        session,
        principal.tenant_id,
        user_id=user_id,
        role_keys=role_keys or [],
        period=period,
    )


@router.get("/{policy_id}", response_model=QuotaPolicyRead, responses=ERROR_RESPONSES)
async def get_quota_policy(
    policy_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
) -> QuotaPolicyRead:
    policy = await service.get_policy(session, principal.tenant_id, policy_id)
    return QuotaPolicyRead.model_validate(policy)


@router.patch("/{policy_id}", response_model=QuotaPolicyRead, responses=ERROR_RESPONSES)
async def update_quota_policy(
    policy_id: uuid.UUID,
    payload: QuotaPolicyUpdate,
    principal: WritePrincipal,
    session: SessionDep,
) -> QuotaPolicyRead:
    policy = await service.get_policy(session, principal.tenant_id, policy_id)
    policy = await service.update_policy(session, policy, payload)
    return QuotaPolicyRead.model_validate(policy)


@router.delete("/{policy_id}", status_code=status.HTTP_204_NO_CONTENT, responses=ERROR_RESPONSES)
async def delete_quota_policy(
    policy_id: uuid.UUID,
    principal: WritePrincipal,
    session: SessionDep,
) -> Response:
    policy = await service.get_policy(session, principal.tenant_id, policy_id)
    await service.delete_policy(session, policy)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
