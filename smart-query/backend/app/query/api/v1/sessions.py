"""Data-plane sessions and the SSE turn stream."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import Principal, require_any_permission, require_permission
from app.query.execution import ensure_snapshot_queryable
from app.query.generators import TurnContext, TurnGenerator, build_turn_generator
from app.query.sse import SseTurnStream
from app.schemas.common import ERROR_RESPONSES, ErrorEnvelope
from app.schemas.query import (
    SessionCreateResult,
    SessionRead,
    TurnCreate,
    TurnList,
    TurnRead,
)
from app.services import query as service
from app.services.query import TurnStateStore
from app.services.query_audit import SqlTurnRecorder

router = APIRouter(prefix="/sessions", tags=["query-sessions"])

RunPrincipal = Annotated[Principal, Depends(require_permission("query:run"))]
ReadPrincipal = Annotated[
    Principal,
    Depends(require_any_permission(("session:read:self", "session:read:all"))),
]
SessionDep = Annotated[AsyncSession, Depends(get_session)]

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _turn_generator(request: Request) -> TurnGenerator:
    generator: TurnGenerator | None = getattr(request.app.state, "turn_generator", None)
    if generator is None:
        generator = build_turn_generator(
            request.app.state.settings,
            session_factory=request.app.state.session_factory,
        )
        request.app.state.turn_generator = generator
    return generator


@router.post(
    "",
    response_model=SessionCreateResult,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
    summary="Create a data-plane session bound to the current release",
)
async def create_session(
    principal: RunPrincipal,
    session: SessionDep,
) -> SessionCreateResult:
    row = await service.create_session(session, principal)
    assert row.release_id is not None
    return SessionCreateResult(session_id=row.id, release_id=row.release_id)


@router.get(
    "/{session_id}",
    response_model=SessionRead,
    responses=ERROR_RESPONSES,
    summary="Read one session (own, or any with session:read:all)",
)
async def get_session_detail(
    session_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
) -> SessionRead:
    row = await service.get_session(
        session,
        principal,
        session_id,
        read_all=principal.has_permission("session:read:all"),
    )
    return SessionRead.model_validate(row)


@router.get(
    "/{session_id}/turns",
    response_model=TurnList,
    responses=ERROR_RESPONSES,
    summary="Read turn history (own, or any with session:read:all)",
)
async def list_turns(
    session_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TurnList:
    rows, total = await service.list_turns(
        session,
        principal,
        session_id,
        read_all=principal.has_permission("session:read:all"),
        limit=limit,
        offset=offset,
    )
    return TurnList(
        items=[TurnRead.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{session_id}/turns",
    response_class=StreamingResponse,
    responses={
        **ERROR_RESPONSES,
        200: {
            "description": "SSE stream of accepted/intent/.../terminal events",
            "content": {"text/event-stream": {}},
        },
        422: {
            "model": ErrorEnvelope,
            "description": (
                "请求校验失败，或 release 绑定的数据源不可用"
                "（error.details.reason = datasource_unverified / datasource_probe_failed）"
            ),
        },
    },
    summary="Ask a question; returns text/event-stream",
)
async def create_turn(
    session_id: uuid.UUID,
    payload: TurnCreate,
    request: Request,
    principal: RunPrincipal,
    session: SessionDep,
) -> StreamingResponse:
    session_row = await service.get_session(
        session,
        principal,
        session_id,
        read_all=False,
        for_update=True,
    )
    # The release pins the datasource; an unavailable one must fail here, before
    # a pending turn is persisted or the stream starts.
    snapshot = await service.release_snapshot(session, principal.tenant_id, session_row.release_id)
    await ensure_snapshot_queryable(session, snapshot)
    turn = await service.begin_turn(session, principal, session_row, payload)
    history = await service.recent_history(
        session,
        session_id,
        before_turn_index=turn.turn_index,
    )
    # Capture plain values before rollback expires the ORM instances.
    bound_session_id = session_row.id
    bound_release_id = session_row.release_id
    turn_id = turn.id
    question = turn.question
    clarification = turn.clarification
    # End the read transaction before the long-lived response starts.
    await session.rollback()

    session_factory = request.app.state.session_factory
    recorder = SqlTurnRecorder(
        session_factory,
        turn_id=turn_id,
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        release_id=bound_release_id,
        perm_fp=principal.perm_fp,
        roles=tuple(sorted(principal.roles)),
    )
    context = TurnContext(
        session_id=bound_session_id,
        turn_id=turn_id,
        release_id=bound_release_id,
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        question=question,
        clarification=clarification,
        history=history,
        release_snapshot=snapshot,
        perm_fp=principal.perm_fp,
        roles=tuple(sorted(principal.roles)),
        sql_recorder=recorder,
    )
    settings = request.app.state.settings
    state = TurnStateStore(session_factory, turn_id, recorder)
    stream = SseTurnStream(
        request=request,
        generator=_turn_generator(request),
        context=context,
        state=state,
        heartbeat_seconds=settings.sse_heartbeat_seconds,
        turn_timeout_seconds=settings.sse_turn_timeout_seconds,
        terminal_audit_seconds=settings.sse_terminal_audit_seconds,
        event_publisher=getattr(request.app.state, "business_event_publisher", None),
    )
    return StreamingResponse(
        stream.stream(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


__all__ = ["router"]
