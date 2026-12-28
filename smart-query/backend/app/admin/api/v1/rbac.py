"""RBAC read endpoints (M0 protected sample: requires role:read)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import Principal, require_permission
from app.models.rbac import Permission
from app.schemas.auth import PermissionItem
from app.schemas.common import ERROR_RESPONSES

router = APIRouter(prefix="/rbac", tags=["rbac"])


@router.get(
    "/permissions",
    response_model=list[PermissionItem],
    responses=ERROR_RESPONSES,
    summary="List permission points for the current tenant",
)
async def list_permissions(
    principal: Annotated[Principal, Depends(require_permission("role:read"))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[PermissionItem]:
    rows = await session.scalars(
        select(Permission)
        .where(Permission.tenant_id == principal.tenant_id)
        .order_by(Permission.code)
    )
    return [PermissionItem.model_validate(row) for row in rows.all()]
