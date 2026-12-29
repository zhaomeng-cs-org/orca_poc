"""Event publishing behind one interface, split by delivery guarantee.

* :class:`OutboxPublisher` — Tier A. ``publish`` only inserts a ``cp_outbox``
  row into the caller's session; the caller commits it with the business
  change, and ``app.outbox.relay`` sends it later.
* :class:`DirectEventPublisher` — Tier B. Best-effort direct send with three
  exponential-backoff attempts; after that the event is dropped and counted as
  ``mq_send_dropped_total{event_type="..."}`` with a WARN log.

Callers choose the publisher per event type; there is deliberately no
"fallback from outbox to direct send" because Tier A must never be lossy.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.mq.envelope import EventEnvelope
from app.mq.metrics import MQ_METRICS
from app.mq.watchdog import MetricsCounters
from app.outbox.service import enqueue

logger = structlog.get_logger(__name__)

Sender = Callable[[EventEnvelope], Any]
Sleeper = Callable[[float], Awaitable[None]]


class EventPublisher(Protocol):
    async def publish(self, envelope: EventEnvelope) -> None: ...


class OutboxPublisher:
    """Tier A publisher: stage the event in the caller's transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def publish(self, envelope: EventEnvelope) -> None:
        raw_id = envelope.event_id
        try:
            event_id = uuid.UUID(raw_id)
        except ValueError:
            event_id = uuid.uuid4()
        await enqueue(
            self._session,
            tenant_id=uuid.UUID(envelope.tenant_id),
            event_type=envelope.event_type,
            payload=dict(envelope.payload),
            event_id=event_id,
            event_version=envelope.version,
        )


class DirectEventPublisher:
    """Tier B publisher: direct send, three attempts, then counted drop."""

    def __init__(
        self,
        sender: Sender,
        *,
        max_attempts: int = 3,
        base_delay_seconds: float = 0.2,
        counters: MetricsCounters | None = None,
        sleeper: Sleeper | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._sender = sender
        self._max_attempts = max_attempts
        self._base_delay = base_delay_seconds
        self._counters = counters or MQ_METRICS
        self._sleep = sleeper or asyncio.sleep

    @property
    def counters(self) -> MetricsCounters:
        return self._counters

    async def publish(self, envelope: EventEnvelope) -> bool:
        """Send the envelope; returns False when it was dropped."""
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                await asyncio.to_thread(self._sender, envelope)
                return True
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "mq.direct_send.failed",
                    event_type=envelope.event_type,
                    event_id=envelope.event_id,
                    attempt=attempt,
                    max_attempts=self._max_attempts,
                    error=str(exc)[:200],
                )
                if attempt < self._max_attempts:
                    await self._sleep(self._base_delay * (2 ** (attempt - 1)))
        self._counters.inc("mq_send_dropped_total", event_type=envelope.event_type)
        logger.error(
            "mq.direct_send.dropped",
            event_type=envelope.event_type,
            event_id=envelope.event_id,
            attempts=self._max_attempts,
            error=str(last_error)[:200] if last_error else None,
        )
        return False
