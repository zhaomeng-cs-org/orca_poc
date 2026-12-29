"""Read-only query history contracts (``dp_query_turn`` + ``dp_query_sql``).

Two red lines are part of the contract, not a UI choice:

* this surface is **read only** — no delete/update route exists; removing
  history is a tenant-wide compliance job, never an interactive action;
* ``role_snapshot`` is the principal snapshot **as of the turn**, so the
  detail payload names it explicitly (``role_snapshot_scope = "at_turn"``).
  Readers must not mistake it for the caller's current permissions.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel

#: ``dp_query_sql.status`` plus the defensive fallbacks used by the audit row
#: writer (``running`` while a statement is in flight, ``unknown`` when a
#: terminal turn somehow reached persistence without a generator record).
HistoryStatus = Literal["ok", "blocked", "failed", "clarify", "running", "unknown"]
HistoryStatusFilter = Literal["ok", "blocked", "failed", "clarify"]


class QueryHistoryItem(BaseModel):
    """One list row. ``status`` is the SQL audit status, not the turn status."""

    turn_id: uuid.UUID
    session_id: uuid.UUID
    user_id: uuid.UUID | None
    question: str
    status: HistoryStatus
    turn_status: str
    error_code: str | None
    latency_ms: int | None
    row_count: int | None
    datasource_id: uuid.UUID | None
    created_at: datetime


class QueryHistoryList(BaseModel):
    """Keyset page: ``next_cursor`` is an opaque ``(created_at, id)`` token."""

    items: list[QueryHistoryItem]
    next_cursor: str | None
    limit: int


class AppliedPolicyRead(BaseModel):
    type: str
    detail: dict[str, Any]


class QueryHistoryDetail(BaseModel):
    turn_id: uuid.UUID
    session_id: uuid.UUID
    user_id: uuid.UUID | None
    question: str
    answer: str | None
    status: HistoryStatus
    turn_status: str
    error_code: str | None
    error_message: str | None
    latency_ms: int | None
    row_count: int | None
    duration_ms: int | None
    datasource_id: uuid.UUID | None
    #: Model output and the safety-layer output that actually ran. Values that
    #: appeared as inline string literals are replaced with ``?`` before the
    #: response (see ``sql_redacted``); parameterised statements pass through.
    draft_sql: str | None
    rewritten_sql: str | None
    sql_redacted: bool
    applied_policies: list[AppliedPolicyRead]
    #: Semantic hits captured with the turn (fallback: tables parsed from SQL).
    tables: list[str]
    metrics: list[str]
    #: Principal snapshot at turn time — **not** the reader's current RBAC.
    perm_fp: str | None
    role_snapshot: list[Any]
    role_snapshot_scope: Literal["at_turn"] = "at_turn"
    trace: dict[str, Any]
    created_at: datetime


__all__ = [
    "AppliedPolicyRead",
    "HistoryStatus",
    "HistoryStatusFilter",
    "QueryHistoryDetail",
    "QueryHistoryItem",
    "QueryHistoryList",
]
