"""Push consumer wrapper with Redis-backed idempotency."""

from __future__ import annotations

from typing import Any

import structlog

from app.mq.config import MqClientConfig
from app.mq.dedup import RedisDedupStore
from app.mq.envelope import EventEnvelope, InvalidEnvelopeError

logger = structlog.get_logger(__name__)


class IdempotentHandler:
    """Bridges a plain envelope handler to the SDK's consume callback.

    Return ``ConsumeResult.SUCCESS`` when the event is processed **or** is a
    duplicate; return ``ConsumeResult.FAILURE`` when processing raised, so the
    broker retries (and eventually dead-letters) the message.
    """

    def __init__(
        self,
        handler: Any,
        dedup: RedisDedupStore | None = None,
    ) -> None:
        self._handler = handler
        self._dedup = dedup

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
        consumer: Any | None = None,
    ) -> None:
        self._config = config
        self._group = group
        self._topic = topic
        self._bridge = IdempotentHandler(handler, dedup)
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
