"""RocketMQ consumers: push listener and supervised pull receiver.

Push mode (``PushEventConsumer``) is kept for the spike record. The M3 choice
is pull mode (``PullEventConsumer``) driven by
:class:`app.mq.watchdog.ConsumerWatchdog`: after a proxy restart the same
client instance stops receiving settings (40015/50001), while rebuilding a
``SimpleConsumer`` in-process recovers immediately.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import structlog

from app.mq.canary import CANARY_EVENT_TYPE
from app.mq.config import MqClientConfig
from app.mq.dedup import RedisDedupStore
from app.mq.envelope import EventEnvelope, InvalidEnvelopeError

logger = structlog.get_logger(__name__)


class IdempotentHandler:
    """Bridges a plain envelope handler to the SDK's consume callback.

    Return ``ConsumeResult.SUCCESS`` when the event is processed **or** is a
    duplicate; return ``ConsumeResult.FAILURE`` when processing raised, so the
    broker retries (and eventually dead-letters) the message.

    Canary events (``event_type=canary``) are transport probes: they are
    acked, reported to ``on_canary`` and dropped **before** dedupe and before
    the business handler. They must not consume a dedupe key (that would add a
    24 h Redis key per minute) and must never reach ``dp_audit_query_log``.
    """

    def __init__(
        self,
        handler: Any,
        dedup: RedisDedupStore | None = None,
        *,
        on_canary: Callable[[EventEnvelope], None] | None = None,
    ) -> None:
        self._handler = handler
        self._dedup = dedup
        self._on_canary = on_canary

    def handle(self, message: Any) -> bool:
        """Process one SDK message; ``True`` means ack, ``False`` means retry."""
        try:
            envelope = EventEnvelope.from_body(message.body)
        except InvalidEnvelopeError:
            logger.exception(
                "mq.consume.invalid_envelope",
                message_id=getattr(message, "message_id", None),
            )
            # Malformed events are not retryable; returning False lets the
            # broker exhaust retries and move the message to the DLQ.
            return False

        if envelope.event_type == CANARY_EVENT_TYPE:
            if self._on_canary is not None:
                self._on_canary(envelope)
            logger.debug(
                "mq.consume.canary",
                event_id=envelope.event_id,
                message_id=getattr(message, "message_id", None),
            )
            return True

        claimed = True
        if self._dedup is not None:
            claimed = self._dedup.claim(envelope.event_id)
            if not claimed:
                logger.info(
                    "mq.consume.duplicate",
                    event_id=envelope.event_id,
                    message_id=getattr(message, "message_id", None),
                )
                return True
        try:
            self._handler(envelope)
        except Exception:
            if self._dedup is not None:
                self._dedup.release(envelope.event_id)
            logger.exception(
                "mq.consume.failed",
                event_id=envelope.event_id,
                message_id=getattr(message, "message_id", None),
                delivery_attempt=getattr(message, "delivery_attempt", None),
            )
            return False
        return True


class PushEventConsumer:
    """A push consumer that delivers validated :class:`EventEnvelope` objects."""

    def __init__(
        self,
        config: MqClientConfig,
        group: str,
        topic: str,
        handler: Any,
        *,
        dedup: RedisDedupStore | None = None,
        on_canary: Callable[[EventEnvelope], None] | None = None,
        consumer: Any | None = None,
    ) -> None:
        self._config = config
        self._group = group
        self._topic = topic
        self._bridge = IdempotentHandler(handler, dedup, on_canary=on_canary)
        self._consumer = consumer
        self._started = False

    def _build_listener(self) -> Any:
        from rocketmq.v5.consumer.push import ConsumeResult, MessageListener

        bridge = self._bridge

        class _EnvelopeListener(MessageListener):  # type: ignore[misc]
            def consume(self, message: Any) -> Any:
                return ConsumeResult.SUCCESS if bridge.handle(message) else ConsumeResult.FAILURE

        return _EnvelopeListener()

    def start(self) -> None:
        if self._started:
            return
        if self._consumer is None:
            from rocketmq.v5.consumer.push import PushConsumer
            from rocketmq.v5.model import FilterExpression

            try:
                from rocketmq.v5.client import ClientConfiguration, Credentials
            except ImportError as exc:  # pragma: no cover - optional extra
                raise RuntimeError(
                    "rocketmq-python-client is not installed; run `uv sync --extra mq`"
                ) from exc
            client_config = ClientConfiguration(
                self._config.endpoints,
                Credentials(),
                namespace=self._config.namespace,
                request_timeout=self._config.request_timeout_seconds,
            )
            self._consumer = PushConsumer(
                client_config,
                self._group,
                self._build_listener(),
                {self._topic: FilterExpression()},
            )
        self._consumer.startup()
        self._started = True
        logger.info(
            "mq.consumer.started",
            group=self._group,
            topic=self._topic,
            endpoints=self._config.endpoints,
        )

    def shutdown(self) -> None:
        if self._consumer is not None and self._started:
            self._consumer.shutdown()
        self._started = False
        logger.info("mq.consumer.stopped", group=self._group, topic=self._topic)


class PullEventConsumer:
    """A pull (``SimpleConsumer``) receiver for low-volume event streams.

    ``receive_batch`` pulls up to ``max_messages``, runs the idempotent handler
    on each envelope, and acks only successful/duplicate messages. A failed
    message is left unacked so it becomes visible again after
    ``invisible_seconds`` (the broker then counts a delivery attempt).

    The SDK uploads client settings asynchronously after ``startup``; calling
    ``receive`` too early makes the proxy return ``50001``/``40015``. Startup
    therefore waits ``settings_wait_seconds`` (observed safe at 5 s) before the
    first poll. RocketMQ also rejects invisible durations below 10 s (``40011``).
    """

    MIN_INVISIBLE_SECONDS = 10

    def __init__(
        self,
        config: MqClientConfig,
        group: str,
        topic: str,
        handler: Any,
        *,
        dedup: RedisDedupStore | None = None,
        on_canary: Callable[[EventEnvelope], None] | None = None,
        max_messages: int = 32,
        invisible_seconds: int = 30,
        settings_wait_seconds: float = 5.0,
        consumer: Any | None = None,
    ) -> None:
        if invisible_seconds < self.MIN_INVISIBLE_SECONDS:
            raise ValueError(f"invisible_seconds must be >= {self.MIN_INVISIBLE_SECONDS}")
        self._config = config
        self._group = group
        self._topic = topic
        self._bridge = IdempotentHandler(handler, dedup, on_canary=on_canary)
        self._max_messages = max_messages
        self._invisible_seconds = invisible_seconds
        self._settings_wait_seconds = settings_wait_seconds
        self._consumer = consumer
        self._started = False

    @property
    def group(self) -> str:
        return self._group

    @property
    def topic(self) -> str:
        return self._topic

    def start(self) -> None:
        if self._started:
            return
        if self._consumer is None:
            try:
                from rocketmq.v5.client import ClientConfiguration, Credentials
                from rocketmq.v5.consumer.simple import SimpleConsumer
                from rocketmq.v5.model import FilterExpression
            except ImportError as exc:  # pragma: no cover - optional extra
                raise RuntimeError(
                    "rocketmq-python-client is not installed; run `uv sync --extra mq`"
                ) from exc
            client_config = ClientConfiguration(
                self._config.endpoints,
                Credentials(),
                namespace=self._config.namespace,
                request_timeout=self._config.request_timeout_seconds,
            )
            self._consumer = SimpleConsumer(
                client_config,
                self._group,
                {self._topic: FilterExpression()},
            )
        self._consumer.startup()
        self._started = True
        if self._settings_wait_seconds > 0:
            time.sleep(self._settings_wait_seconds)
        logger.info(
            "mq.pull_consumer.started",
            group=self._group,
            topic=self._topic,
            endpoints=self._config.endpoints,
        )

    def receive_batch(self) -> int:
        """Pull and process one batch; returns the number of received messages.

        The returned count is the liveness signal: a non-zero value means the
        broker delivered data, even if a handler failed and the message was not
        acked. Exceptions (timeouts aside) propagate to the watchdog.
        """
        if not self._started:
            self.start()
        consumer = self._consumer
        if consumer is None:  # pragma: no cover - start() always builds one
            raise RuntimeError("pull consumer is not running")
        messages = consumer.receive(self._max_messages, self._invisible_seconds)
        if not messages:
            return 0
        for message in messages:
            if not self._bridge.handle(message):
                logger.warning(
                    "mq.pull_consumer.not_acked",
                    group=self._group,
                    message_id=getattr(message, "message_id", None),
                )
                continue
            try:
                consumer.ack(message)
            except Exception:
                logger.exception(
                    "mq.pull_consumer.ack_failed",
                    group=self._group,
                    message_id=getattr(message, "message_id", None),
                )
        return len(messages)

    def close(self) -> None:
        if self._consumer is not None and self._started:
            try:
                self._consumer.shutdown()
            finally:
                self._started = False
        logger.info("mq.pull_consumer.stopped", group=self._group, topic=self._topic)
