"""Data-plane session, turn and SSE event contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

SessionStatus = Literal["active", "archived"]
TurnStatus = Literal[
    "pending",
    "running",
    "done",
    "error",
    "clarify",
    "cancelled",
]
PolicyType = Literal["row_filter", "column_mask", "limit"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# session / turn REST contracts
# --------------------------------------------------------------------------
class SessionCreateResult(BaseModel):
    session_id: uuid.UUID
    release_id: uuid.UUID


class SessionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID | None
    release_id: uuid.UUID | None
    title: str | None
    status: SessionStatus
    turn_count: int
    started_at: datetime
    ended_at: datetime | None
    created_at: datetime
    updated_at: datetime


class TurnCreate(_Strict):
    question: str = Field(min_length=1, max_length=4000)
    clarification: str | None = Field(default=None, max_length=2000)


class TurnRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    turn_index: int
    question: str
    clarification: str | None
    answer: str | None
    status: TurnStatus
    error_code: str | None
    latency_ms: int | None
    created_at: datetime


class TurnList(BaseModel):
    items: list[TurnRead]
    total: int
    limit: int
    offset: int


# --------------------------------------------------------------------------
# SSE event payloads. ``seq`` and ``turn_id`` are added by the transport.
# --------------------------------------------------------------------------
class TurnEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_name: ClassVar[str]


class TableHit(_Strict):
    id: str
    name: str


class MetricHit(_Strict):
    code: str
    name: str


class AcceptedEvent(TurnEvent):
    event_name = "accepted"
    release_id: uuid.UUID


class IntentEvent(TurnEvent):
    event_name = "intent"
    intent: str
    entities: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    ambiguity: list[dict[str, Any]] = Field(default_factory=list)


class SemanticHitsEvent(TurnEvent):
    event_name = "semantic_hits"
    tables: list[TableHit] = Field(default_factory=list)
    metrics: list[MetricHit] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)


class SqlDraftEvent(TurnEvent):
    event_name = "sql_draft"
    sql: str
    dialect: str


class AppliedPolicy(_Strict):
    type: PolicyType
    detail: dict[str, Any] = Field(default_factory=dict)


class SqlCheckedEvent(TurnEvent):
    event_name = "sql_checked"
    sql_rewritten: str
    applied_policies: list[AppliedPolicy] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PreviewColumn(_Strict):
    name: str
    type: str


class RowsPreviewEvent(TurnEvent):
    event_name = "rows_preview"
    columns: list[PreviewColumn] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = Field(ge=0)
    truncated: bool = False


class ChartSeries(_Strict):
    name: str
    data: list[Any] = Field(default_factory=list)


class ChartSpecEvent(TurnEvent):
    event_name = "chart_spec"
    chart_type: str
    x: str | None = None
    y: str | None = None
    series: list[ChartSeries] = Field(default_factory=list)
    reason: str = ""


class DoneEvent(TurnEvent):
    event_name = "done"
    latency_ms: int = Field(ge=0)
    usage: dict[str, Any] = Field(default_factory=dict)


class ErrorEvent(TurnEvent):
    event_name = "error"
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    recoverable: bool
    suggested_action: str | None = None


class ClarifyEvent(TurnEvent):
    event_name = "clarify"
    question: str
    options: list[str] = Field(default_factory=list)
    field: str


TurnEventPayload = (
    AcceptedEvent
    | IntentEvent
    | SemanticHitsEvent
    | SqlDraftEvent
    | SqlCheckedEvent
    | RowsPreviewEvent
    | ChartSpecEvent
    | DoneEvent
    | ErrorEvent
    | ClarifyEvent
)

TERMINAL_EVENTS: tuple[type[TurnEvent], ...] = (DoneEvent, ErrorEvent, ClarifyEvent)

EVENT_ORDER: dict[type[TurnEvent], int] = {
    AcceptedEvent: 0,
    IntentEvent: 1,
    SemanticHitsEvent: 2,
    SqlDraftEvent: 3,
    SqlCheckedEvent: 4,
    RowsPreviewEvent: 5,
    ChartSpecEvent: 6,
    DoneEvent: 7,
    ErrorEvent: 7,
    ClarifyEvent: 7,
}

__all__ = [
    "EVENT_ORDER",
    "TERMINAL_EVENTS",
    "AcceptedEvent",
    "AppliedPolicy",
    "ChartSeries",
    "ChartSpecEvent",
    "ClarifyEvent",
    "DoneEvent",
    "ErrorEvent",
    "IntentEvent",
    "MetricHit",
    "PolicyType",
    "PreviewColumn",
    "RowsPreviewEvent",
    "SemanticHitsEvent",
    "SessionCreateResult",
    "SessionRead",
    "SessionStatus",
    "SqlCheckedEvent",
    "SqlDraftEvent",
    "TableHit",
    "TurnCreate",
    "TurnEvent",
    "TurnEventPayload",
    "TurnList",
    "TurnRead",
    "TurnStatus",
]
