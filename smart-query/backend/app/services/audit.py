"""Audit query log: same-transaction writes and read-only retrieval.

Red line: audit rows are written synchronously in the caller's business
transaction (``session.add`` only; the caller commits), never sent through
RocketMQ. A business commit either includes its audit row or neither exists.
The admin API itself is read-only.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.query import AuditQueryLog


@dataclass(frozen=True, slots=True)
class AuditPage:
    items: list[AuditQueryLog]
    total: int
    limit: int
    offset: int


def record_audit(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    action: str,
    status: str = "success",
    user_id: uuid.UUID | None = None,
    session_id: uuid.UUID | None = None,
    turn_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    detail: dict[str, Any] | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> AuditQueryLog:
    """Stage one audit row in the caller's transaction.

    Deliberately synchronous and transactional: do **not** wrap this in an MQ
    publish or a fire-and-forget task. The caller must commit (or roll back)
    together with the business change.
    """
    row = AuditQueryLog(
        tenant_id=tenant_id,
        user_id=user_id,
        session_id=session_id,
        turn_id=turn_id,
        action=action,
        status=status,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=dict(detail or {}),
        ip_address=ip_address,
        user_agent=user_agent,
    )
    session.add(row)
    return row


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
