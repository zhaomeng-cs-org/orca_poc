"""Read-only query history (list + detail).

Authorization is two independent checks, exactly as the contract requires:
``session:read:self`` lets a caller read their own turns and ``audit:read``
lets them read the whole tenant. Granting ``audit:read`` does not silently
grant the self permission and vice versa — both routes accept either, but the
service narrows a self-only caller to their own sessions on the server side.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.rbac import Principal, require_any_permission
from app.schemas.common import ERROR_RESPONSES
from app.schemas.query_history import (
    HistoryStatusFilter,
    QueryHistoryDetail,
    QueryHistoryItem,
    QueryHistoryList,
)
from app.services import query_history as service

router = APIRouter(prefix="/query-history", tags=["query-history"])

#: Either check alone is enough to enter; the service decides the row scope.
ReadPrincipal = Annotated[
    Principal,
    Depends(require_any_permission(("session:read:self", "audit:read"))),
]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _scope_user(principal: Principal) -> uuid.UUID | None:
    """``None`` means "tenant-wide" (audit:read); otherwise force the caller."""
    return None if principal.has_permission("audit:read") else principal.user_id


@router.get("", response_model=QueryHistoryList, responses=ERROR_RESPONSES)
async def list_query_history(
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query()] = None,
    user_id: uuid.UUID | None = None,
    datasource_id: uuid.UUID | None = None,
    status_filter: Annotated[HistoryStatusFilter | None, Query(alias="status")] = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    keyword: str | None = None,
) -> QueryHistoryList:
    scope_user_id = _scope_user(principal)
    try:
        page = await service.list_history(
            session,
            principal.tenant_id,
            limit=limit,
            cursor=cursor,
            scope_user_id=scope_user_id,
            # A self-only caller's user_id is ignored: the hard scope wins.
            user_id=user_id if scope_user_id is None else None,
            datasource_id=datasource_id,
            status=status_filter,
            started_at=started_at,
            ended_at=ended_at,
            keyword=keyword,
        )
    except service.InvalidCursorError as exc:
        raise AppError(
            "Invalid pagination cursor",
            code=ErrorCode.VALIDATION_FAILED,
            http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
            details={"reason": "invalid_cursor"},
        ) from exc
    return QueryHistoryList(
        items=[
            QueryHistoryItem(
                turn_id=turn.id,
                session_id=turn.session_id,
                user_id=owner_id,
                question=turn.question,
                status=service.item_status(sql),
                turn_status=turn.status,
                error_code=(sql.error_code if sql is not None else None) or turn.error_code,
                latency_ms=turn.latency_ms,
                row_count=sql.row_count if sql is not None else None,
                datasource_id=sql.datasource_id if sql is not None else None,
                created_at=turn.created_at,
            )
            for turn, sql, owner_id in page.items
        ],
        next_cursor=page.next_cursor,
        limit=page.limit,
    )


@router.get("/{turn_id}", response_model=QueryHistoryDetail, responses=ERROR_RESPONSES)
async def get_query_history_detail(
    turn_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
) -> QueryHistoryDetail:
    row = await service.get_history_detail(
        session,
        principal.tenant_id,
        turn_id,
        scope_user_id=_scope_user(principal),
    )
    return QueryHistoryDetail.model_validate(service.detail_payload(row))
