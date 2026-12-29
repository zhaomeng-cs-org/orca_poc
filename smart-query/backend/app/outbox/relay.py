"""Standalone relay for the Tier A transactional outbox.

Run it as its own process (it never imports the admin/query ASGI apps)::

    python -m app.outbox.relay            # loop forever
    python -m app.outbox.relay --once     # drain one batch and exit

Delivery contract: a row is marked ``sent`` only after the broker acknowledges
the send. Failures keep the row ``pending`` with ``attempts + 1`` and an
exponential ``next_attempt_at``. After ``max_attempts`` the row becomes
``failed`` and is counted/logged at ERROR — it is never silently deleted.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.db import create_engine, create_session_factory
from app.models.outbox import OutboxEvent
from app.mq.config import MqClientConfig
from app.mq.envelope import EventEnvelope
from app.mq.metrics import MQ_METRICS
from app.mq.producer import RocketMqProducer
from app.mq.watchdog import MetricsCounters

logger = structlog.get_logger(__name__)

Sender = Callable[[EventEnvelope], Any]


@dataclass(frozen=True, slots=True)
class RelayConfig:
    batch_size: int = 50
    max_attempts: int = 10
    base_backoff_seconds: float = 2.0
    max_backoff_seconds: float = 300.0
    poll_interval_seconds: float = 5.0


@dataclass(frozen=True, slots=True)
class RelayRunResult:
    sent: int = 0
    retried: int = 0
    failed: int = 0

    @property
    def processed(self) -> int:
        return self.sent + self.retried + self.failed


class OutboxRelay:
    """Polls pending rows and sends them; safe to run with several replicas.

    ``SELECT ... FOR UPDATE SKIP LOCKED`` lets relays share the table: two
    processes never send the same row at the same time, and a crashed process
    releases its rows when the transaction ends.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        sender: Sender,
        *,
        config: RelayConfig | None = None,
        counters: MetricsCounters | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._sender = sender
        self._config = config or RelayConfig()
        self._counters = counters or MQ_METRICS
        self._now = now or (lambda: datetime.now(UTC))

    @property
    def counters(self) -> MetricsCounters:
        return self._counters

    async def run_once(self) -> RelayRunResult:
        sent = retried = failed = 0
        async with self._session_factory() as session:
            now = self._now()
            rows = (
                await session.scalars(
                    select(OutboxEvent)
                    .where(
                        OutboxEvent.status == "pending",
                        OutboxEvent.next_attempt_at <= now,
                    )
                    .order_by(OutboxEvent.created_at, OutboxEvent.id)
                    .limit(self._config.batch_size)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for row in rows:
                outcome = await self._deliver(session, row, now=now)
                if outcome == "sent":
                    sent += 1
                elif outcome == "failed":
                    failed += 1
                else:
                    retried += 1
            await session.commit()
        if sent or retried or failed:
            logger.info("outbox.relay.batch", sent=sent, retried=retried, failed=failed)
        return RelayRunResult(sent=sent, retried=retried, failed=failed)

    async def _deliver(self, session: AsyncSession, row: OutboxEvent, *, now: datetime) -> str:
        envelope = EventEnvelope(
            event_id=str(row.event_id),
            tenant_id=str(row.tenant_id),
            occurred_at=row.created_at,
            version=row.event_version,
            event_type=row.event_type,
            payload=row.payload,
        )
        try:
            # The gRPC producer is synchronous; keep the event loop free.
            await asyncio.to_thread(self._sender, envelope)
        except Exception as exc:
            return self._record_failure(row, exc, now=now)
        row.status = "sent"
        row.sent_at = now
        row.last_error = None
        self._counters.inc("mq_outbox_sent_total")
        return "sent"

    def _record_failure(self, row: OutboxEvent, exc: Exception, *, now: datetime) -> str:
        row.attempts += 1
        row.last_error = str(exc)[:2000]
        self._counters.inc("mq_outbox_send_failed_total")
        if row.attempts >= self._config.max_attempts:
            row.status = "failed"
            self._counters.inc("mq_outbox_failed_total")
            logger.error(
                "outbox.relay.row_failed",
                outbox_id=str(row.id),
                event_id=str(row.event_id),
                event_type=row.event_type,
                attempts=row.attempts,
                error=row.last_error,
            )
            return "failed"
        delay = min(
            self._config.base_backoff_seconds * (2 ** (row.attempts - 1)),
            self._config.max_backoff_seconds,
        )
        row.next_attempt_at = now + timedelta(seconds=delay)
        logger.warning(
            "outbox.relay.send_failed",
            outbox_id=str(row.id),
            event_id=str(row.event_id),
            event_type=row.event_type,
            attempts=row.attempts,
            retry_in_seconds=delay,
            error=row.last_error,
        )
        return "retried"

    async def run_forever(self) -> None:
        while True:
            result = await self.run_once()
            if result.processed == 0:
                await asyncio.sleep(self._config.poll_interval_seconds)


async def _run(args: argparse.Namespace) -> None:
    settings = get_settings()
    engine = create_engine(settings, service_name="outbox-relay")
    session_factory = create_session_factory(engine)
    topic = os.environ.get("SMQ_MQ_EVENT_TOPIC", "smq-events")
    producer = RocketMqProducer(MqClientConfig.from_env(), (topic,))
    producer.start()

    def sender(envelope: EventEnvelope) -> str:
        return producer.send_event(envelope, topic=topic)

    relay = OutboxRelay(
        session_factory,
        sender,
        config=RelayConfig(
            batch_size=args.batch_size,
            max_attempts=args.max_attempts,
            poll_interval_seconds=args.interval,
        ),
    )
    try:
        if args.once:
            result = await relay.run_once()
            logger.info("outbox.relay.drained", processed=result.processed)
        else:
            logger.info("outbox.relay.started", topic=topic)
            await relay.run_forever()
    finally:
        producer.shutdown()
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Relay cp_outbox rows to RocketMQ")
    parser.add_argument("--once", action="store_true", help="drain one batch and exit")
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--max-attempts", type=int, default=10)
    parser.add_argument("--interval", type=float, default=5.0, help="idle poll seconds")
    args = parser.parse_args(argv)
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
