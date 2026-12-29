"""Data-plane session, turn persistence and pre-flight quota checks."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import NotFoundError, QuotaExceededError, ReleaseNotActiveError
from app.core.rbac import Principal
from app.models.query import QuerySession, QueryTurn
from app.models.semantic import Release
from app.query.generators import TurnHistory
from app.schemas.query import TurnCreate
from app.services.query_audit import SqlAuditRecord, drop_unknown_refs, upsert_sql_record
from app.services.quota import effective_quota
from app.services.release import active_activation


def _session_not_found() -> NotFoundError:
    return NotFoundError("Session not found", details={"reason": "session_not_found"})


def _turn_not_found() -> NotFoundError:
    return NotFoundError("Turn not found", details={"reason": "turn_not_found"})


async def current_release_id(session: AsyncSession, principal: Principal) -> uuid.UUID:
    """Resolve user > role/group > tenant activation, then fail closed."""
    candidates: list[tuple[str, str | None]] = [
        ("user", str(principal.user_id)),
        *(("group", role) for role in sorted(principal.roles)),
        ("tenant", None),
    ]
    for target_type, target_key in candidates:
        try:
            activation = await active_activation(
                session, principal.tenant_id, target_type, target_key
            )
        except ReleaseNotActiveError:
            continue
        return activation.release_id
    raise ReleaseNotActiveError(
        "No active release for this principal",
        details={"reason": "no_active_release", "target_type": "tenant"},
    )


async def create_session(session: AsyncSession, principal: Principal) -> QuerySession:
    release_id = await current_release_id(session, principal)
    row = QuerySession(
        tenant_id=principal.tenant_id,
        user_id=principal.user_id,
        release_id=release_id,
        status="active",
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def get_session(
    session: AsyncSession,
    principal: Principal,
    session_id: uuid.UUID,
    *,
    read_all: bool,
    for_update: bool = False,
) -> QuerySession:
    stmt = select(QuerySession).where(
        QuerySession.tenant_id == principal.tenant_id,
        QuerySession.id == session_id,
    )
    if not read_all:
        stmt = stmt.where(QuerySession.user_id == principal.user_id)
    if for_update:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt)
    if row is None:
        # Another user's session is indistinguishable from a missing one.
        raise _session_not_found()
    return row


async def check_quota(session: AsyncSession, principal: Principal) -> None:
    """Read the effective caps and compare them with existing turn counts."""
    now = datetime.now(UTC)
    periods = (
        ("day", now.replace(hour=0, minute=0, second=0, microsecond=0)),
        ("month", now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)),
    )
    for period, period_start in periods:
        resolved = await effective_quota(
            session,
            principal.tenant_id,
            user_id=principal.user_id,
            role_keys=sorted(principal.roles),
            period=period,  # type: ignore[arg-type]
        )
        limit = resolved.effective.max_queries
        if limit is None:
            continue
        used = await session.scalar(
            select(func.count())
            .select_from(QueryTurn)
            .join(QuerySession, QuerySession.id == QueryTurn.session_id)
            .where(
                QueryTurn.tenant_id == principal.tenant_id,
                QuerySession.user_id == principal.user_id,
                QueryTurn.created_at >= period_start,
                QueryTurn.status != "cancelled",
            )
        )
        if int(used or 0) >= limit:
            raise QuotaExceededError(
                "Query quota exceeded",
                details={
                    "reason": "quota_exceeded",
                    "period": period,
                    "limit": limit,
                    "used": int(used or 0),
                },
            )


async def begin_turn(
    session: AsyncSession,
    principal: Principal,
    session_row: QuerySession,
    payload: TurnCreate,
) -> QueryTurn:
    """Serialise turn allocation on the session row and persist ``pending``."""
    await check_quota(session, principal)
    turn_index = session_row.turn_count + 1
    session_row.turn_count = turn_index
    row = QueryTurn(
        tenant_id=principal.tenant_id,
        session_id=session_row.id,
        turn_index=turn_index,
        question=payload.question,
        clarification=payload.clarification,
        status="pending",
        trace={"clarification": payload.clarification, "events": []},
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return row


async def recent_history(
    session: AsyncSession,
    session_id: uuid.UUID,
    *,
    before_turn_index: int,
    limit: int = 3,
) -> tuple[TurnHistory, ...]:
    rows = list(
        (
            await session.scalars(
                select(QueryTurn)
                .where(
                    QueryTurn.session_id == session_id,
                    QueryTurn.turn_index < before_turn_index,
                )
                .order_by(QueryTurn.turn_index.desc())
                .limit(limit)
            )
        ).all()
    )
    rows.reverse()
    return tuple(
        TurnHistory(
            turn_index=row.turn_index,
            question=row.question,
            answer=row.answer,
            status=row.status,
        )
        for row in rows
    )


async def release_snapshot(
    session: AsyncSession, tenant_id: uuid.UUID, release_id: uuid.UUID | None
) -> dict[str, Any]:
    if release_id is None:
        return {}
    snapshot = await session.scalar(
        select(Release.snapshot).where(
            Release.tenant_id == tenant_id,
            Release.release_id == release_id,
        )
    )
    return dict(snapshot or {})


async def list_turns(
    session: AsyncSession,
    principal: Principal,
    session_id: uuid.UUID,
    *,
    read_all: bool,
    limit: int,
    offset: int,
) -> tuple[list[QueryTurn], int]:
    await get_session(session, principal, session_id, read_all=read_all)
    total = await session.scalar(
        select(func.count()).select_from(QueryTurn).where(QueryTurn.session_id == session_id)
    )
    rows = list(
        (
            await session.scalars(
                select(QueryTurn)
                .where(QueryTurn.session_id == session_id)
                .order_by(QueryTurn.turn_index)
                .limit(limit)
                .offset(offset)
            )
        ).all()
    )
    return rows, int(total or 0)


async def _apply_sql_audit(
    session: AsyncSession,
    turn: QueryTurn,
    sql_record: dict[str, Any] | None,
) -> None:
    """Write the turn's ``dp_query_sql`` row in the caller's transaction."""
    if sql_record is None:
        # Unexpected early failure: still leave explicit evidence rather than a
        # terminal turn with no audit row at all.
        if turn.status == "clarify":
            sql_record = {
                "status": "clarify",
                "details": {"reason": "clarify_without_generator_record"},
            }
        elif turn.status in {"error", "cancelled"}:
            sql_record = {
                "status": "failed",
                "error_code": turn.error_code,
                "details": {"reason": "terminal_error_without_generator_record"},
            }
        elif turn.status == "done":
            # A done turn must still own an audit row. This path is currently
            # unreachable (a done turn always has a generator record) but the
            # fallback keeps "terminal turn implies an audit row" true if a
            # future generator forgets to call the recorder.
            sql_record = {
                "status": "ok",
                "details": {
                    "reason": "missing_generator_record",
                    "turn_status": turn.status,
                },
            }
        else:
            sql_record = {
                "status": "unknown",
                "details": {
                    "reason": "missing_generator_record",
                    "turn_status": turn.status,
                },
            }
    record = SqlAuditRecord(
        status=str(sql_record.get("status") or "failed"),
        draft_sql=sql_record.get("draft_sql"),
        rewritten_sql=sql_record.get("rewritten_sql"),
        dialect=str(sql_record.get("dialect") or "postgresql"),
        datasource_id=sql_record.get("datasource_id"),
        release_id=sql_record.get("release_id"),
        duration_ms=sql_record.get("duration_ms"),
        row_count=sql_record.get("row_count"),
        error_code=sql_record.get("error_code"),
        error_message=sql_record.get("error_message"),
        details=dict(sql_record.get("details") or {}),
        explain=dict(sql_record.get("explain") or {}),
    )
    # The generator may have captured a datasource/release that was deleted
    # before this terminal transaction. Never let a stale audit reference roll
    # the turn back; null it and annotate details.stale_refs instead.
    await drop_unknown_refs(session, turn.tenant_id, record)
    await upsert_sql_record(
        session,
        turn_id=turn.id,
        tenant_id=sql_record.get("tenant_id") or turn.tenant_id,
        record=record,
        perm_fp=sql_record.get("perm_fp"),
        roles=tuple(sql_record.get("roles") or ()),
    )


async def finish_turn(
    session_factory: async_sessionmaker[AsyncSession],
    turn_id: uuid.UUID,
    *,
    status: str,
    answer: str | None = None,
    latency_ms: int | None = None,
    error_code: str | None = None,
    event_names: list[str] | None = None,
    usage: dict[str, Any] | None = None,
    sql_record: dict[str, Any] | None = None,
) -> None:
    async with session_factory() as session:
        row = await session.get(QueryTurn, turn_id)
        if row is None:
            return
        if row.status not in {"pending", "running", "cancelled"}:
            return
        row.status = status
        if answer is not None:
            row.answer = answer
        if latency_ms is not None:
            row.latency_ms = latency_ms
        row.error_code = error_code
        trace = dict(row.trace or {})
        trace["events"] = event_names or []
        if usage is not None:
            row.usage = usage
            prompt_tokens = usage.get("input_tokens")
            completion_tokens = usage.get("output_tokens")
            if isinstance(prompt_tokens, int):
                row.prompt_tokens = prompt_tokens
            if isinstance(completion_tokens, int):
                row.completion_tokens = completion_tokens
            trace["usage"] = usage
        row.trace = trace
        # Same transaction as the terminal turn state: a finished turn always
        # has its SQL audit row (ok / blocked / failed / clarify).
        await _apply_sql_audit(session, row, sql_record)
        await session.commit()


async def cancel_turn(
    session_factory: async_sessionmaker[AsyncSession],
    turn_id: uuid.UUID,
    *,
    event_names: list[str],
    sql_record: dict[str, Any] | None = None,
) -> None:
    await finish_turn(
        session_factory,
        turn_id,
        status="cancelled",
        error_code="client_disconnected",
        event_names=event_names,
        sql_record=sql_record
        or {
            "status": "failed",
            "error_code": "client_disconnected",
            "details": {"reason": "client_disconnected"},
        },
    )


async def get_turn(session: AsyncSession, session_id: uuid.UUID, turn_id: uuid.UUID) -> QueryTurn:
    row = await session.scalar(
        select(QueryTurn).where(QueryTurn.session_id == session_id, QueryTurn.id == turn_id)
    )
    if row is None:
        raise _turn_not_found()
    return row


class TurnStateStore:
    """Small adapter used by the SSE transport to close one turn."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        turn_id: uuid.UUID,
        recorder: Any = None,
    ) -> None:
        self.session_factory = session_factory
        self.turn_id = turn_id
        self.recorder = recorder

    async def finish(
        self,
        *,
        status: str,
        answer: str | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
        event_names: list[str] | None = None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        await finish_turn(
            self.session_factory,
            self.turn_id,
            status=status,
            answer=answer,
            latency_ms=latency_ms,
            error_code=error_code,
            event_names=event_names,
            usage=usage,
            sql_record=self.recorder.snapshot() if self.recorder is not None else None,
        )

    async def cancel(self, *, event_names: list[str]) -> None:
        record = self.recorder.snapshot() if self.recorder is not None else None
        if record is not None:
            record = {
                **record,
                "status": "failed",
                "error_code": "client_disconnected",
                "details": {
                    **(record.get("details") or {}),
                    "reason": "client_disconnected",
                },
            }
        await cancel_turn(
            self.session_factory,
            self.turn_id,
            event_names=event_names,
            sql_record=record,
        )


__all__ = [
    "TurnStateStore",
    "begin_turn",
    "cancel_turn",
    "check_quota",
    "create_session",
    "current_release_id",
    "finish_turn",
    "get_session",
    "get_turn",
    "list_turns",
    "recent_history",
    "release_snapshot",
]
