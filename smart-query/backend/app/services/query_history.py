"""Read-only query history over ``dp_query_turn`` / ``dp_query_sql``.

Scope rules (enforced here, never in the UI):

* the tenant always comes from the principal;
* without ``audit:read`` the caller may only see turns whose session belongs
  to them — the service forces ``user_id`` to the caller, so a crafted
  ``user_id`` query parameter cannot widen visibility;
* a turn belonging to another user is reported as *not found* rather than
  forbidden (no existence oracle).

Pagination is keyset over ``(created_at, id)`` in descending order: an OFFSET
page drifts when rows are inserted and gets slower the deeper it goes.
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import sqlglot
from sqlalchemy import Select, and_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import TokenType

from app.core.errors import ErrorCode, NotFoundError
from app.models.query import QuerySession, QuerySql, QueryTurn
from app.schemas.query_history import HistoryStatus
from app.sqlguard import doris, pg
from app.sqlguard.ir import Query as IrQuery
from app.sqlguard.ir import SubquerySource, TableSource, iter_subqueries, query_sources

#: Columns are the list surface; each row joins the session (owner) and the
#: single SQL audit row (status / datasource / metrics).
_HistoryRow = tuple[QueryTurn, QuerySql | None, uuid.UUID | None]


@dataclass(frozen=True, slots=True)
class HistoryPage:
    items: list[_HistoryRow]
    next_cursor: str | None
    limit: int


class InvalidCursorError(ValueError):
    """The opaque cursor could not be decoded."""


# ---------------------------------------------------------------------------
# cursor codec
# ---------------------------------------------------------------------------
def encode_cursor(created_at: datetime, row_id: uuid.UUID) -> str:
    """Encode ``(created_at, id)`` as an opaque URL-safe token."""
    payload = json.dumps(
        {"created_at": created_at.isoformat(), "id": str(row_id)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        created_at = datetime.fromisoformat(str(payload["created_at"]))
        row_id = uuid.UUID(str(payload["id"]))
    except (binascii.Error, UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
        raise InvalidCursorError("cursor is not a valid page token") from exc
    if created_at.tzinfo is None:
        raise InvalidCursorError("cursor timestamp must be timezone-aware")
    return created_at, row_id


# ---------------------------------------------------------------------------
# SQL display sanitisation
# ---------------------------------------------------------------------------
_STRING_TOKEN_TYPES = frozenset(
    {
        TokenType.STRING,
        TokenType.NATIONAL_STRING,
        TokenType.HEX_STRING,
        TokenType.BIT_STRING,
        TokenType.RAW_STRING,
        TokenType.HEREDOC_STRING,
        TokenType.UNICODE_STRING,
    }
)


def sanitize_sql(sql: str | None, dialect: str) -> tuple[str | None, bool]:
    """Return ``(display_sql, redacted)`` for an audited statement.

    The safety layer binds row-filter values, but a model can still emit
    ``WHERE city = 'beijing'`` as an inline string. History is shown to a
    wider audience than the original asker, so every inline string literal is
    replaced with ``?`` before it leaves the service. A statement that cannot
    even be tokenised is withheld entirely (fail closed) instead of displayed
    unredacted.
    """
    if not sql:
        return None, False
    read = "postgres" if dialect in {"pg", "postgresql"} else dialect
    try:
        tokens = sqlglot.Tokenizer(dialect=read).tokenize(sql)
    except Exception:  # sqlglot raises several tokenizer-specific errors
        return None, True

    spans = [
        (token.start, token.end) for token in tokens if token.token_type in _STRING_TOKEN_TYPES
    ]
    if not spans:
        return sql, False

    out: list[str] = []
    last = 0
    for start, end in sorted(spans):
        if start < last:
            continue
        out.append(sql[last:start])
        out.append("?")
        last = end + 1
    out.append(sql[last:])
    return "".join(out), True


# ---------------------------------------------------------------------------
# semantic hits fallback
# ---------------------------------------------------------------------------
def _table_names_from_sql(sql: str | None, dialect: str) -> list[str]:
    """Best-effort table list for rows written before hits were persisted."""
    if not sql:
        return []
    parser = pg if dialect in {"pg", "postgresql"} else doris
    try:
        root = parser.parse(sql)
    except Exception:
        return []
    names: list[str] = []
    seen: set[str] = set()
    queries: list[IrQuery] = [root, *iter_subqueries(root)]
    cte_names = {cte.name for item in queries for cte in item.ctes}
    for query in queries:
        for source in query_sources(query):
            if isinstance(source, SubquerySource):
                continue
            if (
                isinstance(source, TableSource)
                and source.name not in cte_names
                and source.name not in seen
            ):
                seen.add(source.name)
                names.append(source.name)
    return names


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, (str, int))]


def _policy_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, dict) and isinstance(item.get("type"), str):
            detail = item.get("detail")
            out.append({"type": item["type"], "detail": detail if isinstance(detail, dict) else {}})
    return out


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------
def _base_query(
    tenant_id: uuid.UUID,
    *,
    scope_user_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    datasource_id: uuid.UUID | None,
    status: str | None,
    started_at: datetime | None,
    ended_at: datetime | None,
    keyword: str | None,
) -> Select[Any]:
    stmt = (
        select(QueryTurn, QuerySql, QuerySession.user_id)
        .join(QuerySession, QuerySession.id == QueryTurn.session_id)
        .outerjoin(QuerySql, QuerySql.turn_id == QueryTurn.id)
        .where(QueryTurn.tenant_id == tenant_id)
    )
    if scope_user_id is not None:
        # Hard scope: a self-only reader can never widen this via filters.
        stmt = stmt.where(QuerySession.user_id == scope_user_id)
    elif user_id is not None:
        stmt = stmt.where(QuerySession.user_id == user_id)
    if datasource_id is not None:
        stmt = stmt.where(QuerySql.datasource_id == datasource_id)
    if status is not None:
        stmt = stmt.where(QuerySql.status == status)
    if started_at is not None:
        stmt = stmt.where(QueryTurn.created_at >= started_at)
    if ended_at is not None:
        stmt = stmt.where(QueryTurn.created_at <= ended_at)
    if keyword:
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(QueryTurn.question.ilike(f"%{escaped}%", escape="\\"))
    return stmt


async def list_history(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    cursor: str | None = None,
    scope_user_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    datasource_id: uuid.UUID | None = None,
    status: str | None = None,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    keyword: str | None = None,
) -> HistoryPage:
    """Return one keyset page, newest first, plus the next cursor."""
    stmt = _base_query(
        tenant_id,
        scope_user_id=scope_user_id,
        user_id=user_id,
        datasource_id=datasource_id,
        status=status,
        started_at=started_at,
        ended_at=ended_at,
        keyword=keyword,
    )
    if cursor is not None:
        cursor_at, cursor_id = decode_cursor(cursor)
        stmt = stmt.where(tuple_(QueryTurn.created_at, QueryTurn.id) < (cursor_at, cursor_id))
    stmt = stmt.order_by(QueryTurn.created_at.desc(), QueryTurn.id.desc()).limit(limit + 1)
    rows = [tuple(row) for row in (await session.execute(stmt)).all()]
    # One extra row only tells us "there is more"; the cursor comes from the
    # last row actually returned so the next page starts strictly after it.
    has_more = len(rows) > limit
    page_rows: list[_HistoryRow] = rows[:limit]
    next_cursor = (
        encode_cursor(page_rows[-1][0].created_at, page_rows[-1][0].id)
        if has_more and page_rows
        else None
    )
    return HistoryPage(items=page_rows, next_cursor=next_cursor, limit=limit)


# ---------------------------------------------------------------------------
# detail
# ---------------------------------------------------------------------------
async def get_history_detail(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    turn_id: uuid.UUID,
    *,
    scope_user_id: uuid.UUID | None = None,
) -> _HistoryRow:
    """Fetch one turn; hide other users' turns from self-only readers as 404."""
    conditions = [QueryTurn.id == turn_id, QueryTurn.tenant_id == tenant_id]
    if scope_user_id is not None:
        conditions.append(QuerySession.user_id == scope_user_id)
    row = (
        await session.execute(
            select(QueryTurn, QuerySql, QuerySession.user_id)
            .join(QuerySession, QuerySession.id == QueryTurn.session_id)
            .outerjoin(QuerySql, QuerySql.turn_id == QueryTurn.id)
            .where(and_(*conditions))
        )
    ).first()
    if row is None:
        raise NotFoundError(
            "Query turn not found",
            code=ErrorCode.NOT_FOUND,
            details={"reason": "query_turn_not_found"},
        )
    return (row[0], row[1], row[2])


def item_status(sql: QuerySql | None) -> HistoryStatus:
    return cast(HistoryStatus, sql.status if sql is not None else "unknown")


def detail_payload(row: _HistoryRow) -> dict[str, Any]:
    """Assemble the detail response dict (kept here so tests reuse it)."""
    turn, sql, owner_id = row
    dialect = (sql.dialect if sql is not None else None) or "postgresql"
    draft_sql, draft_redacted = sanitize_sql(sql.draft_sql if sql is not None else None, dialect)
    rewritten_sql, rewritten_redacted = sanitize_sql(
        sql.rewritten_sql if sql is not None else None, dialect
    )
    details = dict(sql.details or {}) if sql is not None else {}
    tables = _string_list(details.get("tables"))
    if not tables:
        tables = _table_names_from_sql(draft_sql or rewritten_sql, dialect)
    return {
        "turn_id": turn.id,
        "session_id": turn.session_id,
        "user_id": owner_id,
        "question": turn.question,
        "answer": turn.answer,
        "status": item_status(sql),
        "turn_status": turn.status,
        "error_code": (sql.error_code if sql is not None else None) or turn.error_code,
        "error_message": sql.error_message if sql is not None else None,
        "latency_ms": turn.latency_ms,
        "row_count": sql.row_count if sql is not None else None,
        "duration_ms": sql.duration_ms if sql is not None else None,
        "datasource_id": sql.datasource_id if sql is not None else None,
        "draft_sql": draft_sql,
        "rewritten_sql": rewritten_sql,
        "sql_redacted": draft_redacted or rewritten_redacted,
        "applied_policies": _policy_list(details.get("applied_policies")),
        "tables": tables,
        "metrics": _string_list(details.get("metrics")),
        "perm_fp": sql.perm_fp if sql is not None else None,
        "role_snapshot": list(sql.role_snapshot or []) if sql is not None else [],
        "role_snapshot_scope": "at_turn",
        "trace": dict(turn.trace or {}),
        "created_at": turn.created_at,
    }


__all__ = [
    "HistoryPage",
    "InvalidCursorError",
    "decode_cursor",
    "detail_payload",
    "encode_cursor",
    "get_history_detail",
    "item_status",
    "list_history",
    "sanitize_sql",
]
