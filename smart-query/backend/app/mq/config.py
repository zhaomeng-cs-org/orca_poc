"""Configuration for the RocketMQ client wrapper."""

from __future__ import annotations

import os
from dataclasses import dataclass

_DEFAULT_ENDPOINTS = "127.0.0.1:8081"
_DEFAULT_DEDUP_TTL_SECONDS = 24 * 60 * 60


@dataclass(frozen=True, slots=True)
class MqClientConfig:
    """RocketMQ gRPC client settings.

    ``endpoints`` points at the proxy gRPC port (8081 in the compose stack),
    not at the name server. ``namespace`` is empty unless the broker/proxy are
    configured with one.
    """

    endpoints: str = _DEFAULT_ENDPOINTS
    namespace: str = ""
    request_timeout_seconds: int = 3
    producer_group: str = "smq-event-producer"
    dedup_ttl_seconds: int = _DEFAULT_DEDUP_TTL_SECONDS

    @classmethod
    def from_env(cls) -> MqClientConfig:
        """Build settings from ``SMQ_MQ_*`` environment variables."""
        return cls(
            endpoints=os.environ.get("SMQ_MQ_ENDPOINTS", _DEFAULT_ENDPOINTS),
            namespace=os.environ.get("SMQ_MQ_NAMESPACE", ""),
            request_timeout_seconds=int(
                os.environ.get(
                    "SMQ_MQ_REQUEST_TIMEOUT_SECONDS",
                    os.environ.get("SMQ_MQ_REQUEST_TIMEOUT", "3"),
                )
            ),
            producer_group=os.environ.get("SMQ_MQ_PRODUCER_GROUP", "smq-event-producer"),
            dedup_ttl_seconds=int(
                os.environ.get("SMQ_MQ_DEDUP_TTL_SECONDS", str(_DEFAULT_DEDUP_TTL_SECONDS))
            ),
        )
