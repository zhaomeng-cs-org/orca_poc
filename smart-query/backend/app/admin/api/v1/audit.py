"""Read-only query audit log access."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import Principal, require_permission
from app.schemas.audit import AuditQueryList, AuditQueryRead
from app.schemas.common import ERROR_RESPONSES
from app.services import audit as service

router = APIRouter(prefix="/audit", tags=["audit"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("audit:read"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("/queries", response_model=AuditQueryList, responses=ERROR_RESPONSES)
async def list_audit_queries(
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    user_id: uuid.UUID | None = None,
    status: str | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
) -> AuditQueryList:
    page = await service.list_audit_queries(
        session,
        principal.tenant_id,
        limit=limit,
        offset=offset,
        user_id=user_id,
        status=status,
        started_at=started_at,
        ended_at=ended_at,
    )
    return AuditQueryList(
        items=[AuditQueryRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )
