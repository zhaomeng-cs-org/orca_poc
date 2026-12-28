"""Read-only audit query log retrieval (no audit writes from the admin API)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.query import AuditQueryLog


@dataclass(frozen=True, slots=True)
class AuditPage:
    items: list[AuditQueryLog]
    total: int
    limit: int
    offset: int


async def list_audit_queries(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    user_id: uuid.UUID | None = None,
    status: str | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
) -> AuditPage:
    conditions = [AuditQueryLog.tenant_id == tenant_id]
    if user_id is not None:
        conditions.append(AuditQueryLog.user_id == user_id)
    if status is not None:
        conditions.append(AuditQueryLog.status == status)
    if started_at is not None:
        conditions.append(AuditQueryLog.occurred_at >= started_at)
    if ended_at is not None:
        conditions.append(AuditQueryLog.occurred_at <= ended_at)
    total = await session.scalar(select(func.count()).select_from(AuditQueryLog).where(*conditions))
    rows = await session.scalars(
        select(AuditQueryLog)
        .where(*conditions)
        .order_by(AuditQueryLog.occurred_at.desc(), AuditQueryLog.id)
        .limit(limit)
        .offset(offset)
    )
    return AuditPage(list(rows.all()), int(total or 0), limit, offset)
