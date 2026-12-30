"""Tier B business events emitted at the end of a query turn.

These are best-effort signals for analytics/monitoring; they are never allowed
to block or fail the SSE response. Each event carries the standard four-field
envelope (``event_id`` is a fresh UUID, so consumers can de-dupe).

Red line for ``query.failed``: the payload carries **no** SQL text, connection
string, credential or stack trace. Only ``error_code`` and a truncated
``error_message`` leave the process; everything else is an identifier.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from app.mq.envelope import EventEnvelope
from app.mq.events import QUERY_COMPLETED, QUERY_FAILED, QUERY_SLOW

# A turn slower than this emits an extra ``query.slow`` event. Constant, not a
# setting: it is an SLO statement shared with dashboards.
QUERY_SLOW_THRESHOLD_MS = 5000.0

# Error text is truncated before it is put on the bus.
ERROR_MESSAGE_MAX_LENGTH = 300


class TerminalContext(Protocol):
    @property
    def session_id(self) -> uuid.UUID: ...

    @property
    def turn_id(self) -> uuid.UUID: ...

    @property
    def release_id(self) -> uuid.UUID | None: ...

    @property
    def tenant_id(self) -> uuid.UUID: ...


def _identifiers(ctx: TerminalContext) -> dict[str, Any]:
    return {
        "tenant_id": str(ctx.tenant_id),
        "session_id": str(ctx.session_id),
        "turn_id": str(ctx.turn_id),
        "release_id": str(ctx.release_id) if ctx.release_id is not None else None,
    }


def truncate_error_message(message: str | None) -> str | None:
    if message is None:
        return None
    return message[:ERROR_MESSAGE_MAX_LENGTH]


def build_terminal_events(
    ctx: TerminalContext,
    *,
    status: str,
    latency_ms: int | None,
    error_code: str | None = None,
    error_message: str | None = None,
    usage: dict[str, Any] | None = None,
    slow_threshold_ms: float = QUERY_SLOW_THRESHOLD_MS,
) -> list[EventEnvelope]:
    """Build the Tier B envelopes for one terminal turn state.

    ``status`` is the persisted turn status (``done`` / ``error`` / ``clarify``).
    Successful terminals produce ``query.completed``; ``error`` produces
    ``query.failed``; a slow turn additionally produces ``query.slow``.
    """
    tenant_id = str(ctx.tenant_id)
    identifiers = _identifiers(ctx)
    events: list[EventEnvelope] = []

    if status == "error":
        events.append(
            EventEnvelope.create(
                tenant_id=tenant_id,
                event_type=QUERY_FAILED,
                payload={
                    **identifiers,
                    "status": status,
                    "latency_ms": latency_ms,
                    "error_code": error_code,
                    "error_message": truncate_error_message(error_message),
                },
            )
        )
    else:
        events.append(
            EventEnvelope.create(
                tenant_id=tenant_id,
                event_type=QUERY_COMPLETED,
                payload={
                    **identifiers,
                    "status": status,
                    "latency_ms": latency_ms,
                    "usage": dict(usage or {}),
                },
            )
        )

    if latency_ms is not None and latency_ms >= slow_threshold_ms:
        events.append(
            EventEnvelope.create(
                tenant_id=tenant_id,
                event_type=QUERY_SLOW,
                payload={
                    **identifiers,
                    "latency_ms": latency_ms,
                    "threshold_ms": slow_threshold_ms,
                },
            )
        )
    return events


__all__ = [
    "ERROR_MESSAGE_MAX_LENGTH",
    "QUERY_SLOW_THRESHOLD_MS",
    "TerminalContext",
    "build_terminal_events",
    "truncate_error_message",
]
