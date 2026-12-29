"""Runtime wiring for the M3 pull consumer + watchdog.

The M3 block ships the transport, not business event handlers: a deployment
enables consumption by setting ``SMQ_MQ_CONSUMER_TOPIC`` (and usually
``SMQ_MQ_ENABLED=true``). The default handler logs and acks; later blocks pass
their own handler to :func:`start_consumer_watchdog`.

The watchdog runs in a daemon thread because the gRPC consumer is synchronous.
``/healthz`` reads :meth:`ConsumerWatchdog.healthz_fragment`, so a stalled
consumer turns the liveness fragment to ``stalled``/``fatal``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

import structlog

from app.core.config import Settings
from app.mq.backlog import MqAdminBacklogProbe
from app.mq.config import MqClientConfig
from app.mq.consumer import PullEventConsumer
from app.mq.dedup import RedisDedupStore
from app.mq.metrics import MQ_METRICS
from app.mq.watchdog import ConsumerWatchdog, WatchdogConfig

logger = structlog.get_logger(__name__)


def _log_only_handler(envelope: Any) -> None:
    logger.info(
        "mq.event.unhandled",
        event_id=envelope.event_id,
        event_type=envelope.event_type,
        tenant_id=envelope.tenant_id,
    )


def build_consumer_watchdog(
    settings: Settings,
    handler: Callable[[Any], None] | None = None,
    *,
    dedup: RedisDedupStore | None = None,
    on_fatal: Callable[[], None] | None = None,
) -> ConsumerWatchdog | None:
    """Build (but do not start) a watchdog, or return None when disabled."""
    if not settings.mq_consumer_topic:
        return None
    config = MqClientConfig(
        endpoints=settings.mq_endpoints,
        namespace=settings.mq_namespace,
        request_timeout_seconds=settings.mq_request_timeout_seconds,
        producer_group=settings.mq_consumer_group,
    )
    resolved_handler = handler or _log_only_handler
    resolved_dedup = dedup or RedisDedupStore(settings.redis_url)

    def factory() -> PullEventConsumer:
        consumer = PullEventConsumer(
            config,
            settings.mq_consumer_group,
            settings.mq_consumer_topic,
            resolved_handler,
            dedup=resolved_dedup,
        )
        consumer.start()
        return consumer

    probe = None
    if settings.mq_backlog_command:
        probe = MqAdminBacklogProbe(
            group=settings.mq_consumer_group,
            topic=settings.mq_consumer_topic,
            namesrv=settings.mq_backlog_namesrv,
            command=settings.mq_backlog_command,
        )
    else:
        logger.warning(
            "mq.watchdog.backlog_probe_disabled",
            reason="SMQ_MQ_BACKLOG_COMMAND is empty; only receive errors trigger a rebuild",
        )

    return ConsumerWatchdog(
        factory,
        config=WatchdogConfig(
            idle_threshold_seconds=settings.mq_watchdog_idle_seconds,
            poll_interval_seconds=settings.mq_watchdog_poll_seconds,
            receive_error_threshold=settings.mq_watchdog_error_threshold,
            max_rebuild_failures=settings.mq_watchdog_max_rebuild_failures,
        ),
        backlog_probe=probe,
        counters=MQ_METRICS,
        on_fatal=on_fatal,
    )


class ConsumerRuntime:
    """Owns the watchdog thread and the stop event."""

    def __init__(self, watchdog: ConsumerWatchdog) -> None:
        self._watchdog = watchdog
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="mq-consumer-watchdog", daemon=True)

    @property
    def watchdog(self) -> ConsumerWatchdog:
        return self._watchdog

    def start(self) -> None:
        self._thread.start()
        logger.info("mq.consumer_runtime.started")

    def _run(self) -> None:
        try:
            self._watchdog.run_forever(self._stop)
        except SystemExit:
            logger.error("mq.consumer_runtime.fatal_exit")
            raise
        except Exception:
            logger.exception("mq.consumer_runtime.crashed")
            raise

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        logger.info("mq.consumer_runtime.stopped")


def _hard_exit() -> None:
    """Exit the whole process; ``SystemExit`` in a worker thread would not.

    The watchdog already logged ``mq.watchdog.fatal`` and counted it. The
    orchestrator sees a non-zero exit and restarts the container.
    """
    logger.error("mq.consumer_runtime.exiting_for_restart", exit_code=1)
    os._exit(1)


def start_consumer_watchdog(
    settings: Settings,
    handler: Callable[[Any], None] | None = None,
    *,
    dedup: RedisDedupStore | None = None,
) -> ConsumerRuntime | None:
    watchdog = build_consumer_watchdog(settings, handler, dedup=dedup, on_fatal=_hard_exit)
    if watchdog is None:
        return None
    runtime = ConsumerRuntime(watchdog)
    runtime.start()
    return runtime
