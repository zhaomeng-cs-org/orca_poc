"""Turn generator protocol and the M2 mock implementation."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.config import Settings
from app.schemas.query import (
    AcceptedEvent,
    ChartSeries,
    ChartSpecEvent,
    ClarifyEvent,
    DoneEvent,
    ErrorEvent,
    IntentEvent,
    PreviewColumn,
    RowsPreviewEvent,
    SemanticHitsEvent,
    SqlCheckedEvent,
    SqlDraftEvent,
    TurnEvent,
)


@dataclass(frozen=True, slots=True)
class TurnHistory:
    turn_index: int
    question: str
    answer: str | None
    status: str


@dataclass(frozen=True, slots=True)
class TurnContext:
    """Everything a generator may read for one turn."""

    session_id: uuid.UUID
    turn_id: uuid.UUID
    release_id: uuid.UUID | None
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    question: str
    clarification: str | None
    history: tuple[TurnHistory, ...] = ()
    release_snapshot: dict[str, Any] = field(default_factory=dict)


class TurnGenerator(Protocol):
    """Third block replaces this implementation without changing SSE."""

    def run(self, ctx: TurnContext) -> AsyncIterator[TurnEvent]: ...


class MockTurnGenerator:
    """Deterministic event scripts used until AgentScope/LiteLLM is wired in."""

    def __init__(
        self,
        script: str = "normal",
        *,
        event_delay_seconds: float = 0.0,
        timeout_delay_seconds: float = 3600.0,
    ) -> None:
        if script not in {"normal", "error", "clarify", "timeout"}:
            raise ValueError(f"unknown mock script {script!r}")
        self.script = script
        self.event_delay_seconds = event_delay_seconds
        self.timeout_delay_seconds = timeout_delay_seconds

    async def run(self, ctx: TurnContext) -> AsyncIterator[TurnEvent]:
        if self.script == "timeout":
            yield AcceptedEvent(release_id=ctx.release_id or uuid.UUID(int=0))
            await asyncio.sleep(self.timeout_delay_seconds)
            return
        if self.script == "error":
            events = self._error_events(ctx)
        elif self.script == "clarify" and not ctx.clarification:
            events = self._clarify_events(ctx)
        else:
            events = self._normal_events(ctx)
        for index, event in enumerate(events):
            if index and self.event_delay_seconds:
                await asyncio.sleep(self.event_delay_seconds)
            yield event

    def _normal_events(self, ctx: TurnContext) -> list[TurnEvent]:
        sql = "SELECT 1 AS value LIMIT 200"
        return [
            AcceptedEvent(release_id=ctx.release_id or uuid.UUID(int=0)),
            IntentEvent(
                intent="query",
                entities=[{"type": "mock", "value": ctx.question[:80]}],
                confidence=0.99,
                ambiguity=[],
            ),
            SemanticHitsEvent(tables=[], metrics=[], columns=[]),
            SqlDraftEvent(sql=sql, dialect="pg"),
            SqlCheckedEvent(
                sql_rewritten=sql,
                applied_policies=[
                    {
                        "type": "limit",
                        "detail": {"limit": 200, "reason": "default"},
                    }
                ],
                warnings=[],
            ),
            RowsPreviewEvent(
                columns=[PreviewColumn(name="value", type="integer")],
                rows=[[1]],
                row_count=1,
                truncated=False,
            ),
            ChartSpecEvent(
                chart_type="table",
                x="value",
                y=None,
                series=[ChartSeries(name="value", data=[1])],
                reason="mock table preview",
            ),
            DoneEvent(latency_ms=42, usage={"prompt_tokens": 0, "completion_tokens": 0}),
        ]

    def _error_events(self, ctx: TurnContext) -> list[TurnEvent]:
        return [
            AcceptedEvent(release_id=ctx.release_id or uuid.UUID(int=0)),
            ErrorEvent(
                code="SMQ-COMMON-500",
                message="Mock generator failure",
                details={"reason": "mock_error"},
                recoverable=True,
                suggested_action="retry",
            ),
        ]

    def _clarify_events(self, ctx: TurnContext) -> list[TurnEvent]:
        return [
            AcceptedEvent(release_id=ctx.release_id or uuid.UUID(int=0)),
            IntentEvent(
                intent="query",
                entities=[],
                confidence=0.4,
                ambiguity=[{"field": "time_range"}],
            ),
            ClarifyEvent(
                question="请选择时间范围",
                options=["today", "last_7_days", "last_30_days"],
                field="time_range",
            ),
        ]


def build_turn_generator(settings: Settings, *, session_factory: Any = None) -> TurnGenerator:
    if settings.turn_generator == "mock":
        return MockTurnGenerator(settings.turn_mock_script)
    if settings.turn_generator == "agentscope":
        from app.query.orchestrator import AgentTurnGenerator

        return AgentTurnGenerator(settings, session_factory=session_factory)
    raise ValueError(f"unsupported turn generator {settings.turn_generator!r}")


__all__ = [
    "MockTurnGenerator",
    "TurnContext",
    "TurnGenerator",
    "TurnHistory",
    "build_turn_generator",
]
