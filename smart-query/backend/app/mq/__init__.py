"""Minimal RocketMQ 5.x event-bus client used by the M3 spike.

This package is intentionally not wired into the query request path yet; it is
the smallest reusable wrapper the later M3 blocks can build on:

* :class:`~app.mq.envelope.EventEnvelope` — the versioned event contract
  (``event_id`` / ``tenant_id`` / ``occurred_at`` / ``version``).
* :class:`~app.mq.producer.RocketMqProducer` — synchronous producer.
* :class:`~app.mq.consumer.PushEventConsumer` — push consumer with optional
  Redis-backed idempotency (spike record).
* :class:`~app.mq.consumer.PullEventConsumer` — pull consumer for low-volume
  streams, supervised by
  :class:`~app.mq.watchdog.ConsumerWatchdog`.
* :class:`~app.mq.dedup.RedisDedupStore` — ``SET NX EX`` dedup keyed by
  ``event_id``.

The official gRPC client (``rocketmq-python-client``) is an optional
dependency: it is not on PyPI and is installed from the pinned Apache git
commit (see ``pyproject.toml`` extra ``mq``). Imports of the SDK happen lazily
so the API service keeps starting without the extra installed.
"""

from app.mq.canary import CANARY_EVENT_TYPE, CanaryConfig, CanaryHeartbeat, CanaryTracker
from app.mq.config import MqClientConfig
from app.mq.consumer import IdempotentHandler, PullEventConsumer, PushEventConsumer
from app.mq.dedup import RedisDedupStore
from app.mq.envelope import EventEnvelope
from app.mq.producer import RocketMqProducer
from app.mq.watchdog import ConsumerWatchdog, MetricsCounters, WatchdogConfig

__all__ = [
    "CANARY_EVENT_TYPE",
    "CanaryConfig",
    "CanaryHeartbeat",
    "CanaryTracker",
    "ConsumerWatchdog",
    "EventEnvelope",
    "IdempotentHandler",
    "MetricsCounters",
    "MqClientConfig",
    "PullEventConsumer",
    "PushEventConsumer",
    "RedisDedupStore",
    "RocketMqProducer",
    "WatchdogConfig",
]
