"""Synchronous producer wrapper around the official RocketMQ 5.x gRPC client."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from app.mq.config import MqClientConfig
from app.mq.envelope import EventEnvelope

if TYPE_CHECKING:  # pragma: no cover - import only for type checkers
    from collections.abc import Sequence

logger = structlog.get_logger(__name__)


class MqClientUnavailableError(RuntimeError):
    """Raised when the optional ``rocketmq-python-client`` extra is missing."""


def _client_configuration(config: MqClientConfig) -> Any:
    try:
        from rocketmq.v5.client import ClientConfiguration, Credentials
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise MqClientUnavailableError(
            "rocketmq-python-client is not installed; run `uv sync --extra mq`"
        ) from exc
    return ClientConfiguration(
        config.endpoints,
        Credentials(),
        namespace=config.namespace,
        request_timeout=config.request_timeout_seconds,
    )


class RocketMqProducer:
    """A thin, reusable producer for :class:`EventEnvelope` messages.

    The SDK producer is created on :meth:`start` so constructing this object
    never opens sockets (useful for DI and tests).
    """

    def __init__(
        self,
        config: MqClientConfig,
        topics: Sequence[str],
        *,
        producer: Any | None = None,
    ) -> None:
        if not topics:
            raise ValueError("at least one topic is required")
        self._config = config
        self._topics = tuple(topics)
        self._producer = producer
        self._started = False

    @property
    def topics(self) -> tuple[str, ...]:
        return self._topics

    def start(self) -> None:
        if self._started:
            return
        if self._producer is None:
            from rocketmq.v5.producer import Producer

            self._producer = Producer(_client_configuration(self._config), self._topics)
        self._producer.startup()
        self._started = True
        logger.info("mq.producer.started", topics=self._topics, endpoints=self._config.endpoints)

    def send_event(self, envelope: EventEnvelope, *, topic: str | None = None) -> str:
        """Send one envelope and return the broker message id.

        Sends are synchronous and are **not** retried by this wrapper: if the
        connection fails, the exception propagates to the caller, which decides
        whether the event is retried or dropped. During a broker/proxy restart
        the SDK fails fast (see ``docs/mq-spike.md``).
        """
        if not self._started:
            self.start()
        from rocketmq.v5.model import Message

        assert self._producer is not None
        target = topic or self._topics[0]
        message = Message()
        message.topic = target
        message.body = envelope.body_bytes()
        message.keys = envelope.event_id
        message.tag = envelope.event_type
        for key, value in envelope.properties().items():
            message.add_property(key, value)
        receipt = self._producer.send(message)
        return str(receipt.message_id)

    def shutdown(self) -> None:
        if self._producer is not None and self._started:
            self._producer.shutdown()
        self._started = False
        logger.info("mq.producer.stopped", topics=self._topics)
