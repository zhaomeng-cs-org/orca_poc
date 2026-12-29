"""Consumer watchdog for pull mode.

Why a watchdog: the RocketMQ gRPC proxy loses a client's settings on restart
(``40015 cannot find client settings`` / ``50001`` NPE in
``ReceiveMessageActivity``). Neither push nor pull client instances recover by
themselves; rebuilding the client does. Pull mode makes the rebuild cheap and
deterministic because consumption state lives in broker offsets, not in a
long-lived push stream.

Triggers for a rebuild, with separate labels because their causes differ:

* **receive_error** — ``receive_error_threshold`` consecutive ``receive_batch``
  failures (fast path for a proxy restart). Same instance never self-heals;
  hint: check network/proxy.
* **silent** — the connection answers but nothing arrives:
  * no canary received for ``canary_timeout_seconds`` while canaries are still
    being sent (primary: subscription/routing silently broken), or
  * no message consumed for ``idle_threshold_seconds`` **and** the injected
    backlog probe reports ``>= backlog_threshold`` pending messages
    (supplementary: needs broker admin access and is not always configured).

After ``max_rebuild_failures`` consecutive rebuild failures the watchdog marks
itself fatal and invokes ``on_fatal`` (default: ``SystemExit(1)``) so the
container exits and the orchestrator restarts it. Stalls are counted per
reason (``mq_consumer_stalled_total{reason=...}`` /
``mq_consumer_rebuild_total{reason=...}``) and logged as
``mq.watchdog.stall_receive_error`` / ``mq.watchdog.stall_silent`` with the
different hints; ``/healthz`` exposes ``stall_reason`` and ``liveness_ok`` is
false while stalled or fatal.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import structlog

from app.mq.canary import CanaryTracker

logger = structlog.get_logger(__name__)


class MetricsCounters:
    """Small thread-safe counter registry (Prometheus counter analogue)."""

    def __init__(self) -> None:
        self._values: dict[str, int] = {}
        self._lock = threading.Lock()

    def inc(self, name: str, amount: int = 1, **labels: str) -> None:
        key = name
        if labels:
            rendered = ",".join(f'{key}="{value}"' for key, value in sorted(labels.items()))
            key = f"{name}{{{rendered}}}"
        with self._lock:
            self._values[key] = self._values.get(key, 0) + amount

    def get(self, name: str) -> int:
        with self._lock:
            return self._values.get(name, 0)

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._values)


@dataclass(frozen=True, slots=True)
class WatchdogConfig:
    """Thresholds for stall detection and rebuild/fatal policy."""

    idle_threshold_seconds: float = 300.0
    poll_interval_seconds: float = 5.0
    receive_error_threshold: int = 3
    max_rebuild_failures: int = 3
    backlog_threshold: int = 1
    canary_timeout_seconds: float = 180.0


class ConsumerWatchdog:
    """Owns a pull consumer, polls it, and rebuilds it when consumption stalls."""

    def __init__(
        self,
        consumer_factory: Callable[[], Any],
        *,
        config: WatchdogConfig | None = None,
        backlog_probe: Callable[[], int] | None = None,
        canary_tracker: CanaryTracker | None = None,
        counters: MetricsCounters | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        on_fatal: Callable[[], None] | None = None,
    ) -> None:
        self._factory = consumer_factory
        self._config = config or WatchdogConfig()
        self._backlog_probe = backlog_probe
        self._canary_tracker = canary_tracker
        self._counters = counters or MetricsCounters()
        self._clock = clock
        self._wall_clock = wall_clock
        self._on_fatal = on_fatal or self._exit_container
        self._consumer: Any | None = None
        self._started = False
        self._last_consume_at = clock()
        self._last_consume_wall = wall_clock()
        self._consecutive_receive_errors = 0
        self._consecutive_rebuild_failures = 0
        self._received = 0
        self._rebuilds = 0
        self._rebuild_failures = 0
        self._backlog = 0
        self._backlog_error: str | None = None
        self._stalled = False
        self._stall_reason: str | None = None
        self._last_stall_reason: str | None = None
        self._fatal = False
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        if self._started:
            return
        self._consumer = self._factory()
        self._started = True
        self._last_consume_at = self._clock()
        self._last_consume_wall = self._wall_clock()
        logger.info("mq.watchdog.started", group=getattr(self._consumer, "group", None))

    @property
    def consumer(self) -> Any | None:
        return self._consumer

    @property
    def counters(self) -> MetricsCounters:
        return self._counters

    @property
    def canary_tracker(self) -> CanaryTracker | None:
        return self._canary_tracker

    @property
    def fatal(self) -> bool:
        return self._fatal

    def run_once(self) -> bool:
        """Run one poll+health cycle. Returns false once the watchdog is fatal."""
        with self._lock:
            if self._fatal:
                return False
            consumer = self._consumer
        if consumer is None:
            self._fail_rebuild(RuntimeError("consumer is not running"))
            return not self._fatal

        try:
            received = consumer.receive_batch()
        except Exception as exc:
            with self._lock:
                self._consecutive_receive_errors += 1
                errors = self._consecutive_receive_errors
            self._counters.inc("mq_consumer_receive_errors_total")
            logger.error(
                "mq.watchdog.receive_failed",
                error=str(exc)[:200],
                consecutive_errors=errors,
                threshold=self._config.receive_error_threshold,
            )
        else:
            with self._lock:
                self._consecutive_receive_errors = 0
                if received:
                    self._received += received
                    self._last_consume_at = self._clock()
                    self._last_consume_wall = self._wall_clock()
            if received:
                logger.debug("mq.watchdog.consumed", messages=received)

        self._evaluate()
        return not self._fatal

    def run_forever(self, stop_event: threading.Event | None = None) -> bool:
        """Loop until stopped or fatal. Returns ``True`` when stopped cleanly."""
        self.start()
        try:
            while not self._fatal:
                if stop_event is not None and stop_event.is_set():
                    break
                if not self.run_once():
                    break
                if stop_event is not None:
                    stop_event.wait(self._config.poll_interval_seconds)
                else:
                    time.sleep(self._config.poll_interval_seconds)
        finally:
            self._close_consumer()
        if self._fatal:
            self._on_fatal()
        return not self._fatal

    # -- stall detection / rebuild ----------------------------------------

    def _read_backlog(self) -> int:
        if self._backlog_probe is None:
            return 0
        try:
            backlog = max(0, int(self._backlog_probe()))
        except Exception as exc:
            self._backlog_error = str(exc)[:300]
            logger.warning("mq.watchdog.backlog_probe_failed", error=self._backlog_error)
            return 0
        self._backlog_error = None
        return backlog

    def _evaluate(self) -> None:
        backlog = self._read_backlog()
        stalled_by_canary = self._canary_tracker is not None and self._canary_tracker.is_stalled(
            self._config.canary_timeout_seconds
        )
        canary = self._canary_snapshot()
        with self._lock:
            idle_seconds = max(0.0, self._clock() - self._last_consume_at)
            errors = self._consecutive_receive_errors
            self._backlog = backlog
            stalled_by_error = errors >= self._config.receive_error_threshold
            stalled_by_idle = (
                self._backlog_probe is not None
                and idle_seconds >= self._config.idle_threshold_seconds
                and backlog >= self._config.backlog_threshold
            )
            if stalled_by_error:
                reason: str | None = "receive_error"
            elif stalled_by_idle or stalled_by_canary:
                reason = "silent"
            else:
                reason = None
            self._stalled = reason is not None
            self._stall_reason = reason
            if reason is not None:
                self._last_stall_reason = reason
        if reason is not None:
            self._counters.inc("mq_consumer_stalled_total", reason=reason)
            self._rebuild(
                reason=reason,
                idle_seconds=idle_seconds,
                backlog=backlog,
                errors=errors,
                canary=canary,
            )

    def _canary_snapshot(self) -> dict[str, Any] | None:
        if self._canary_tracker is None:
            return None
        return self._canary_tracker.snapshot(self._config.canary_timeout_seconds)

    def _rebuild(
        self,
        *,
        reason: str,
        idle_seconds: float,
        backlog: int,
        errors: int,
        canary: dict[str, Any] | None,
    ) -> None:
        self._counters.inc("mq_consumer_rebuild_total", reason=reason)
        if reason == "receive_error":
            logger.error(
                "mq.watchdog.stall_receive_error",
                hint="check network/proxy",
                consecutive_errors=errors,
                threshold=self._config.receive_error_threshold,
                idle_seconds=round(idle_seconds, 1),
                backlog=backlog,
            )
        else:
            logger.error(
                "mq.watchdog.stall_silent",
                hint="check subscription/routing",
                idle_seconds=round(idle_seconds, 1),
                backlog=backlog,
                canary=canary,
            )
        self._close_consumer()
        try:
            self._consumer = self._factory()
        except Exception as exc:
            self._fail_rebuild(exc)
            return
        if self._canary_tracker is not None:
            self._canary_tracker.mark_rebuild()
        with self._lock:
            self._rebuilds += 1
            self._consecutive_rebuild_failures = 0
            self._consecutive_receive_errors = 0
            self._last_consume_at = self._clock()
            self._last_consume_wall = self._wall_clock()
            self._stalled = False
            self._stall_reason = None
        logger.info("mq.watchdog.rebuilt", rebuilds=self._rebuilds, reason=reason)

    def _fail_rebuild(self, exc: Exception) -> None:
        with self._lock:
            self._consumer = None
            self._rebuild_failures += 1
            self._consecutive_rebuild_failures += 1
            failures = self._consecutive_rebuild_failures
        self._counters.inc("mq_consumer_rebuild_failures_total")
        logger.error(
            "mq.watchdog.rebuild_failed",
            error=str(exc)[:200],
            consecutive_failures=failures,
            max_failures=self._config.max_rebuild_failures,
        )
        if failures >= self._config.max_rebuild_failures:
            with self._lock:
                self._fatal = True
            self._counters.inc("mq_consumer_fatal_total")
            logger.error(
                "mq.watchdog.fatal",
                message="consumer rebuild failed repeatedly; exiting for orchestrator restart",
                consecutive_failures=failures,
            )

    def _close_consumer(self) -> None:
        consumer, self._consumer = self._consumer, None
        if consumer is None:
            return
        try:
            consumer.close()
        except Exception as exc:
            logger.warning("mq.watchdog.close_failed", error=str(exc)[:200])

    @staticmethod
    def _exit_container() -> None:
        raise SystemExit(1)

    # -- health ------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """Current health, suitable for ``/healthz`` and metrics export."""
        with self._lock:
            idle_seconds = max(0.0, self._clock() - self._last_consume_at)
            return {
                "running": self._consumer is not None and not self._fatal,
                "last_consume_at": self._last_consume_wall,
                "idle_seconds": round(idle_seconds, 1),
                "backlog": self._backlog,
                "backlog_probe_enabled": self._backlog_probe is not None,
                "backlog_error": self._backlog_error,
                "canary_enabled": self._canary_tracker is not None,
                "canary": self._canary_snapshot(),
                "messages_consumed": self._received,
                "consecutive_receive_errors": self._consecutive_receive_errors,
                "rebuilds": self._rebuilds,
                "rebuild_failures": self._rebuild_failures,
                "stalled": self._stalled,
                "stall_reason": self._stall_reason,
                "last_stall_reason": self._last_stall_reason,
                "fatal": self._fatal,
                "counters": self._counters.snapshot(),
            }

    @property
    def liveness_ok(self) -> bool:
        """False while stalled or fatal, so the probe can fail and restart us."""
        return not self._fatal and not self._stalled

    def healthz_fragment(self) -> dict[str, Any]:
        """Fragment to merge into ``/healthz`` with a liveness status."""
        snapshot = self.snapshot()
        status = "fatal" if self._fatal else ("stalled" if self._stalled else "ok")
        return {"status": status, "live": self.liveness_ok, **snapshot}
