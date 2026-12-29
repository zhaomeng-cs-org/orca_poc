"""Per-turn audit of the SQL decision (``dp_query_sql``).

Every turn owns exactly one row (``turn_id`` is unique). The recorder inserts a
``running`` row *before* a guarded statement executes, so a process that dies
mid-execution still leaves evidence of what it was about to run. The final
outcome (``ok`` / ``blocked`` / ``failed`` / ``clarify``) is applied by
:func:`app.services.query.finish_turn` in the same transaction that closes the
turn, which is what guarantees "terminal turn implies an audit row".

The row stores the draft (model output) and rewritten (safety-layer output)
SQL, the release id, the principal fingerprint and role names *as of the
turn* — audit must never re-derive visibility from today's RBAC tables.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.query import QuerySql
from app.models.semantic import Datasource, Release


def sql_fingerprint(sql: str | None) -> str | None:
    if not sql:
        return None
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


async def drop_unknown_refs(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    record: SqlAuditRecord,
) -> dict[str, str]:
    """Null references that no longer exist and record them in ``details``.

    Audit is informational: a snapshot can reference a datasource or release
    that was deleted before the turn finished. Writing that id would trip the
    ``dp_query_sql`` foreign keys, roll back the terminal transaction and leave
    the turn running with no audit row. Callers must run this before every
    ``dp_query_sql`` write (enforced by ``tests/test_query_sql_write_guard.py``).
    """
    stale: dict[str, str] = {}
    if record.datasource_id is not None:
        datasource = await session.get(Datasource, record.datasource_id)
        if datasource is None or datasource.tenant_id != tenant_id:
            stale["datasource_id"] = str(record.datasource_id)
            record.datasource_id = None
    if record.release_id is not None:
        release = await session.scalar(
            select(Release).where(
                Release.release_id == record.release_id,
                Release.tenant_id == tenant_id,
            )
        )
        if release is None:
            stale["release_id"] = str(record.release_id)
            record.release_id = None
    if stale:
        details = dict(record.details or {})
        previous = details.get("stale_refs")
        merged = dict(previous) if isinstance(previous, dict) else {}
        merged.update(stale)
        details["stale_refs"] = merged
        record.details = details
    return stale


@dataclass(slots=True)
class SqlAuditRecord:
    """All mutable fields of one ``dp_query_sql`` row."""

    status: str
    draft_sql: str | None = None
    rewritten_sql: str | None = None
    dialect: str = "postgresql"
    datasource_id: uuid.UUID | None = None
    release_id: uuid.UUID | None = None
    duration_ms: int | None = None
    row_count: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    explain: dict[str, Any] = field(default_factory=dict)

    def values(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "draft_sql": self.draft_sql,
            "rewritten_sql": self.rewritten_sql,
            "sql_hash": sql_fingerprint(self.rewritten_sql or self.draft_sql),
            "dialect": self.dialect,
            "datasource_id": self.datasource_id,
            "release_id": self.release_id,
            "duration_ms": self.duration_ms,
            "row_count": self.row_count,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "details": self.details,
            "explain": self.explain,
        }


async def upsert_sql_record(
    session: AsyncSession,
    *,
    turn_id: uuid.UUID,
    tenant_id: uuid.UUID,
    record: SqlAuditRecord,
    perm_fp: str | None,
    roles: tuple[str, ...],
) -> QuerySql:
    """Insert or update the single row for ``turn_id`` inside ``session``.

    The caller owns the transaction; this helper never commits.
    """
    row = await session.scalar(select(QuerySql).where(QuerySql.turn_id == turn_id))
    values = record.values()
    if row is None:
        row = QuerySql(
            turn_id=turn_id,
            tenant_id=tenant_id,
            perm_fp=perm_fp,
            role_snapshot=list(roles),
            **values,
        )
        session.add(row)
    else:
        for key, value in values.items():
            if key == "details":
                # Audit/details JSON is append-only by convention: an update
                # must not erase keys an earlier writer (e.g. prepare) added.
                # The newer record wins on conflicts.
                value = {**(row.details or {}), **(value or {})}
            setattr(row, key, value)
        row.perm_fp = perm_fp
        row.role_snapshot = list(roles)
    return row


class SqlTurnRecorder:
    """Turn-scoped sink shared by the generator and the SSE terminal writer."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        turn_id: uuid.UUID,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        release_id: uuid.UUID | None = None,
        perm_fp: str | None = None,
        roles: tuple[str, ...] = (),
        persist_now: bool = False,
    ) -> None:
        self.session_factory = session_factory
        self.turn_id = turn_id
        self.tenant_id = tenant_id
        self.user_id = user_id
        self.release_id = release_id
        self.perm_fp = perm_fp
        self.roles = tuple(roles)
        #: When no SSE terminal writer owns the recorder (unit tests, direct
        #: generator use) the final outcome is committed immediately.
        self.persist_now = persist_now
        self._pending: SqlAuditRecord | None = None

    # -- pre-execution ---------------------------------------------------
    async def prepare(
        self,
        *,
        draft_sql: str,
        rewritten_sql: str,
        dialect: str,
        datasource_id: uuid.UUID | None,
        attempt: int,
    ) -> None:
        """Persist a ``running`` row before the adapter is touched."""
        record = SqlAuditRecord(
            status="running",
            draft_sql=draft_sql,
            rewritten_sql=rewritten_sql,
            dialect=dialect,
            datasource_id=datasource_id,
            release_id=self.release_id,
            details={"attempt": attempt},
        )
        self._pending = record
        async with self.session_factory() as session:
            await self._drop_unknown_refs(session, record)
            await upsert_sql_record(
                session,
                turn_id=self.turn_id,
                tenant_id=self.tenant_id,
                record=record,
                perm_fp=self.perm_fp,
                roles=self.roles,
            )
            await session.commit()

    async def _drop_unknown_refs(self, session: AsyncSession, record: SqlAuditRecord) -> None:
        """Backward-compatible wrapper around :func:`drop_unknown_refs`."""
        await drop_unknown_refs(session, self.tenant_id, record)

    # -- terminal outcome -------------------------------------------------
    async def finish(
        self,
        *,
        status: str,
        draft_sql: str | None = None,
        rewritten_sql: str | None = None,
        dialect: str | None = None,
        datasource_id: uuid.UUID | None = None,
        duration_ms: int | None = None,
        row_count: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Record the final outcome, keeping fields prepared before execution."""
        base = self._pending
        record = SqlAuditRecord(
            status=status,
            draft_sql=draft_sql if draft_sql is not None else (base.draft_sql if base else None),
            rewritten_sql=(
                rewritten_sql
                if rewritten_sql is not None
                else (base.rewritten_sql if base else None)
            ),
            dialect=dialect or (base.dialect if base else "postgresql"),
            datasource_id=(
                datasource_id
                if datasource_id is not None
                else (base.datasource_id if base else None)
            ),
            release_id=self.release_id,
            duration_ms=duration_ms,
            row_count=row_count,
            error_code=error_code,
            error_message=error_message,
            # Keep what prepare learned (e.g. details.stale_refs) while letting
            # the terminal outcome override the same keys.
            details={**(base.details if base else {}), **(details or {})},
        )
        self._pending = record
        if self.persist_now:
            async with self.session_factory() as session:
                await self._drop_unknown_refs(session, record)
                await upsert_sql_record(
                    session,
                    turn_id=self.turn_id,
                    tenant_id=self.tenant_id,
                    record=record,
                    perm_fp=self.perm_fp,
                    roles=self.roles,
                )
                await session.commit()

    def snapshot(self) -> dict[str, Any] | None:
        if self._pending is None:
            return None
        return {
            "tenant_id": self.tenant_id,
            "perm_fp": self.perm_fp,
            "roles": self.roles,
            **self._pending.values(),
        }


__all__ = [
    "SqlAuditRecord",
    "SqlTurnRecorder",
    "drop_unknown_refs",
    "sql_fingerprint",
    "upsert_sql_record",
]
