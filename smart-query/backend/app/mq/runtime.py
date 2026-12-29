"""Runtime wiring for the M3 pull consumer + watchdog.

The M3 block ships the transport, not business event handlers: a deployment
enables consumption by setting ``SMQ_MQ_CONSUMER_TOPIC`` (and usually
``SMQ_MQ_ENABLED=true``). The default handler logs and acks; later blocks pass
their own handler to :func:`start_consumer_watchdog`.

The watchdog runs in a daemon thread because the gRPC consumer is synchronous.
A canary heartbeat runs in its own daemon thread, publishing one
``event_type=canary`` message per consumed topic every
``SMQ_MQ_CANARY_INTERVAL_SECONDS``; the consumer drops canaries before dedupe
and reports them to the watchdog, so "no canary for
``SMQ_MQ_CANARY_TIMEOUT_SECONDS``" is a silent-stall signal that needs no
broker admin access. ``/healthz`` reads
:meth:`ConsumerWatchdog.healthz_fragment`, so a stalled consumer turns the
liveness fragment to ``stalled``/``fatal``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any

import structlog

from app.core.config import Settings
from app.mq.backlog import MqAdminBacklogProbe
from app.mq.canary import CanaryConfig, CanaryHeartbeat, CanaryTracker
from app.mq.config import MqClientConfig
from app.mq.consumer import PullEventConsumer
from app.mq.dedup import RedisDedupStore
from app.mq.metrics import MQ_METRICS
from app.mq.producer import RocketMqProducer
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
    handler: Callable[[Any], object] | None = None,
    *,
    dedup: RedisDedupStore | None = None,
    on_fatal: Callable[[], None] | None = None,
    canary_tracker: CanaryTracker | None = None,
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
    tracker = canary_tracker
    if tracker is None and settings.mq_canary_interval_seconds > 0:
        tracker = CanaryTracker()
    on_canary = (lambda _envelope: tracker.mark_received()) if tracker is not None else None

    def factory() -> PullEventConsumer:
        consumer = PullEventConsumer(
            config,
            settings.mq_consumer_group,
            settings.mq_consumer_topic,
            resolved_handler,
            dedup=resolved_dedup,
            on_canary=on_canary,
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
            reason=(
                "SMQ_MQ_BACKLOG_COMMAND is empty; silent stalls rely on the canary heartbeat only"
            ),
        )

    return ConsumerWatchdog(
        factory,
        config=WatchdogConfig(
            idle_threshold_seconds=settings.mq_watchdog_idle_seconds,
            poll_interval_seconds=settings.mq_watchdog_poll_seconds,
            receive_error_threshold=settings.mq_watchdog_error_threshold,
            max_rebuild_failures=settings.mq_watchdog_max_rebuild_failures,
            canary_timeout_seconds=settings.mq_canary_timeout_seconds,
        ),
        backlog_probe=probe,
        canary_tracker=tracker,
        counters=MQ_METRICS,
        on_fatal=on_fatal,
    )


def build_canary_heartbeat(settings: Settings, tracker: CanaryTracker) -> CanaryHeartbeat | None:
    """Build the per-topic canary sender, or None when canaries are disabled."""
    if not settings.mq_consumer_topic or settings.mq_canary_interval_seconds <= 0:
        return None
    config = MqClientConfig(
        endpoints=settings.mq_endpoints,
        namespace=settings.mq_namespace,
        request_timeout_seconds=settings.mq_request_timeout_seconds,
        producer_group=f"{settings.mq_consumer_group}-canary",
    )
    topics = (settings.mq_consumer_topic,)
    producer = RocketMqProducer(config, topics)

    def publish(topic: str, envelope: Any) -> None:
        producer.send_event(envelope, topic=topic)

    return CanaryHeartbeat(
        publish,
        topics,
        tracker,
        config=CanaryConfig(
            interval_seconds=settings.mq_canary_interval_seconds,
            timeout_seconds=settings.mq_canary_timeout_seconds,
        ),
        on_stop=producer.shutdown,
    )


def preload_client_sdk() -> None:
    """Import ``rocketmq`` once on the caller's thread before threads start.

    Both the watchdog thread (pull consumer) and the canary thread (producer)
    import the SDK lazily. ``rocketmq``'s package ``__init__`` imports the
    producer and consumer modules circularly, so two threads entering that
    import graph at the same time raise ``_DeadlockError`` on Python 3.12 and
    the consumer thread dies at startup (observed on the real broker main-link
    verification). Warming the modules here — before either daemon thread is
    started — keeps the in-thread imports to a lock-free ``sys.modules`` hit.

    Missing optional extra is not an error here: the thread reports it with
    the usual actionable message when it tries to build the client.
    """
    try:
        import rocketmq  # noqa: F401
        from rocketmq.v5.client import ClientConfiguration, Credentials  # noqa: F401
        from rocketmq.v5.consumer.simple import SimpleConsumer  # noqa: F401
        from rocketmq.v5.model import FilterExpression, Message  # noqa: F401
        from rocketmq.v5.producer import Producer  # noqa: F401
    except ImportError:
        return


class ConsumerRuntime:
    """Owns the watchdog thread, the canary thread and their stop event."""

    def __init__(
        self, watchdog: ConsumerWatchdog, heartbeat: CanaryHeartbeat | None = None
    ) -> None:
        self._watchdog = watchdog
        self._heartbeat = heartbeat
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="mq-consumer-watchdog", daemon=True)
        self._canary_thread = threading.Thread(
            target=self._run_canary, name="mq-canary-heartbeat", daemon=True
        )

    @property
    def watchdog(self) -> ConsumerWatchdog:
        return self._watchdog

    @property
    def heartbeat(self) -> CanaryHeartbeat | None:
        return self._heartbeat

    def start(self) -> None:
        # Import the SDK on this thread first; see preload_client_sdk().
        preload_client_sdk()
        self._thread.start()
        if self._heartbeat is not None:
            self._canary_thread.start()
        logger.info("mq.consumer_runtime.started", canary=self._heartbeat is not None)

    def _run(self) -> None:
        try:
            self._watchdog.run_forever(self._stop)
        except SystemExit:
            logger.error("mq.consumer_runtime.fatal_exit")
            raise
        except Exception:
            logger.exception("mq.consumer_runtime.crashed")
            raise

    def _run_canary(self) -> None:
        assert self._heartbeat is not None
        try:
            self._heartbeat.run_forever(self._stop)
        except Exception:
            logger.exception("mq.consumer_runtime.canary_crashed")
            raise

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=10)
        if self._heartbeat is not None:
            self._canary_thread.join(timeout=10)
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
    handler: Callable[[Any], object] | None = None,
    *,
    dedup: RedisDedupStore | None = None,
) -> ConsumerRuntime | None:
    watchdog = build_consumer_watchdog(settings, handler, dedup=dedup, on_fatal=_hard_exit)
    if watchdog is None:
        return None
    tracker = watchdog.canary_tracker
    heartbeat = build_canary_heartbeat(settings, tracker) if tracker is not None else None
    logger.info(
        "mq.consumer_runtime.configured",
        topic=settings.mq_consumer_topic,
        canary=heartbeat is not None,
        canary_interval_seconds=settings.mq_canary_interval_seconds,
        canary_timeout_seconds=settings.mq_canary_timeout_seconds,
    )
    runtime = ConsumerRuntime(watchdog, heartbeat)
    runtime.start()
    return runtime
