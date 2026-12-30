"""Canary heartbeat: the only stall probe that needs no broker admin access.

``receive`` returning an empty batch is ambiguous — "no messages" and "the
subscription/routing silently stopped delivering" look identical. The canary
removes the ambiguity: every ``interval_seconds`` this process publishes one
``event_type=canary`` message per consumed topic. The consumer recognises the
type before dedupe and before the business handler, drops it, acks it and
calls :meth:`CanaryTracker.mark_received`.

If a canary was successfully published within the last ``timeout_seconds`` but
none has arrived for ``timeout_seconds``, the watchdog classifies the stall as
``stall_silent`` (subscription/routing problem) and rebuilds the consumer.
Canaries that cannot be *sent* prove nothing about the consumer, so while the
sender has no recent successful publish the watchdog does not judge the
consumer from canaries.

The canary is transport-level probe traffic: it carries no business payload,
never reaches an event handler, never writes ``dp_audit_query_log`` and is
whitelisted out of Redis dedupe (a canary passing through dedupe would burn a
24 h key per minute for no benefit).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import structlog

from app.mq.envelope import EventEnvelope

logger = structlog.get_logger(__name__)

#: Event type the consumer whitelists away from dedupe and business handling.
CANARY_EVENT_TYPE = "canary"
#: Canaries are system traffic, not tenant traffic; ``tenant_id`` must be set.
CANARY_TENANT_ID = "system"


@dataclass(frozen=True, slots=True)
class CanaryConfig:
    """How often to send a canary and how long silence is tolerated."""

    interval_seconds: float = 60.0
    timeout_seconds: float = 180.0


class CanaryTracker:
    """Thread-safe send/receive bookkeeping shared by sender and watchdog.

    ``clock`` is monotonic (elapsed time); ``snapshot`` is for ``/healthz``.
    The tracker starts its silence window at construction: a consumer that
    never receives a canary is stalled after ``timeout_seconds``, not never.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        now = clock()
        self._baseline_at = now
        self._last_received_at: float | None = None
        self._last_send_attempt_at: float | None = None
        self._last_send_ok_at: float | None = None
        self._last_send_error: str | None = None
        self._sent = 0
        self._received = 0
        self._send_failures = 0
        self._lock = threading.Lock()

    def mark_received(self) -> None:
        """Record that the consumer saw a canary."""
        with self._lock:
            self._last_received_at = self._clock()
            self._received += 1

    def mark_sent(self, error: str | None = None) -> None:
        """Record one send attempt (success when ``error`` is None)."""
        with self._lock:
            now = self._clock()
            self._last_send_attempt_at = now
            if error is None:
                self._last_send_ok_at = now
                self._sent += 1
            else:
                # Keep the last error for diagnostics; ``send_failures`` counts.
                self._last_send_error = error
                self._send_failures += 1

    def mark_rebuild(self) -> None:
        """Restart the silence window after a rebuild (avoids a rebuild storm).

        A rebuilt consumer needs a full timeout window to prove it is silent
        again; without this the watchdog would rebuild on every poll until a
        canary arrives.
        """
        with self._lock:
            self._baseline_at = self._clock()

    def _silence_anchor(self) -> float:
        # Called with the lock held.
        if self._last_received_at is None:
            return self._baseline_at
        return max(self._baseline_at, self._last_received_at)

    def silence_seconds(self) -> float:
        with self._lock:
            return max(0.0, self._clock() - self._silence_anchor())

    def is_stalled(self, timeout_seconds: float) -> bool:
        """True when canaries are actually published but none arrives in time.

        Requires a *successful* send within the last ``timeout_seconds``: if the
        sender itself cannot publish (or has never published), canary silence
        says nothing about the consumer.
        """
        with self._lock:
            now = self._clock()
            sent_ok = self._last_send_ok_at
            if sent_ok is None or now - sent_ok > timeout_seconds:
                return False
            return now - self._silence_anchor() >= timeout_seconds

    def snapshot(self, timeout_seconds: float | None = None) -> dict[str, Any]:
        """Diagnostics for ``/healthz``; ages are seconds, not timestamps."""
        timeout = CanaryConfig().timeout_seconds if timeout_seconds is None else timeout_seconds
        with self._lock:
            now = self._clock()
            attempted = self._last_send_attempt_at
            sent_ok = self._last_send_ok_at
            if sent_ok is not None:
                sender_stalled = now - sent_ok > timeout
            else:
                sender_stalled = attempted is not None and now - attempted > timeout
            return {
                "sent": self._sent,
                "received": self._received,
                "send_failures": self._send_failures,
                "last_send_error": self._last_send_error,
                "silence_seconds": round(max(0.0, now - self._silence_anchor()), 1),
                "send_age_seconds": (
                    round(max(0.0, now - attempted), 1) if attempted is not None else None
                ),
                "last_send_ok_age_seconds": (
                    round(max(0.0, now - sent_ok), 1) if sent_ok is not None else None
                ),
                "sender_stalled": sender_stalled,
            }


class CanaryHeartbeat:
    """Publishes one canary per topic every ``interval_seconds``.

    ``publish(topic, envelope)`` is the producer call; the heartbeat owns the
    scheduling and the tracker updates, not the transport. It runs in its own
    daemon thread (see :class:`app.mq.runtime.ConsumerRuntime`) so a slow send
    never delays the watchdog's ``receive`` loop.
    """

    def __init__(
        self,
        publish: Callable[[str, EventEnvelope], object],
        topics: Sequence[str],
        tracker: CanaryTracker,
        *,
        config: CanaryConfig | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        resolved = tuple(dict.fromkeys(topic for topic in topics if topic))
        if not resolved:
            raise ValueError("at least one canary topic is required")
        self._publish = publish
        self._topics = resolved
        self._tracker = tracker
        self._config = config or CanaryConfig()
        self._on_stop = on_stop
        self._sequence = 0

    @property
    def topics(self) -> tuple[str, ...]:
        return self._topics

    def send_once(self) -> int:
        """Send one canary per topic; returns the number of successful sends."""
        delivered = 0
        for topic in self._topics:
            self._sequence += 1
            envelope = EventEnvelope.create(
                tenant_id=CANARY_TENANT_ID,
                event_type=CANARY_EVENT_TYPE,
                payload={"sequence": self._sequence},
            )
            try:
                self._publish(topic, envelope)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"[:300]
                self._tracker.mark_sent(error)
                logger.warning("mq.canary.send_failed", topic=topic, error=error)
            else:
                self._tracker.mark_sent(None)
                delivered += 1
                logger.debug(
                    "mq.canary.sent",
                    topic=topic,
                    event_id=envelope.event_id,
                    sequence=self._sequence,
                )
        return delivered

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        logger.info(
            "mq.canary.started",
            topics=self._topics,
            interval_seconds=self._config.interval_seconds,
            timeout_seconds=self._config.timeout_seconds,
        )
        try:
            while stop_event is None or not stop_event.is_set():
                self.send_once()
                if stop_event is not None:
                    if stop_event.wait(self._config.interval_seconds):
                        break
                else:
                    time.sleep(self._config.interval_seconds)
        finally:
            if self._on_stop is not None:
                try:
                    self._on_stop()
                except Exception as exc:
                    logger.warning("mq.canary.stop_failed", error=str(exc)[:200])
            logger.info("mq.canary.stopped", topics=self._topics)
