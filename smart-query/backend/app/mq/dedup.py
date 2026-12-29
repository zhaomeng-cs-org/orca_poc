"""Redis-backed consumer idempotency.

The key layout is fixed by the M3 contract::

    SET smq:mq:dedup:{event_id} 1 NX EX 86400

``claim`` returns true only for the first delivery seen inside the TTL. The
consumer must release the claim when processing fails, otherwise the broker's
retry delivery would be mistaken for a duplicate and acked without work.

The store is deliberately **synchronous**: RocketMQ push-consumer callbacks run
on SDK worker threads, not on the application's asyncio loop. Async API code
should call it through ``asyncio.to_thread`` if it ever needs dedup directly.
"""

from __future__ import annotations

from typing import Any

import redis

DEFAULT_KEY_PREFIX = "smq:mq:dedup:"


class RedisDedupStore:
    """Idempotency store backed by Redis ``SET NX EX``."""

    def __init__(
        self,
        redis_url: str,
        *,
        ttl_seconds: int = 24 * 60 * 60,
        key_prefix: str = DEFAULT_KEY_PREFIX,
        client: Any | None = None,
    ) -> None:
        self._redis_url = redis_url
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix
        self._client: Any | None = client

    @property
    def ttl_seconds(self) -> int:
        return self._ttl_seconds

    def key(self, event_id: str) -> str:
        return f"{self._key_prefix}{event_id}"

    def _redis(self) -> Any:
        if self._client is None:
            self._client = redis.Redis.from_url(self._redis_url, decode_responses=True)
        return self._client

    def claim(self, event_id: str) -> bool:
        """Atomically claim an event id; false means it was already processed."""
        result = self._redis().set(self.key(event_id), "1", nx=True, ex=self._ttl_seconds)
        return bool(result)

    def release(self, event_id: str) -> None:
        """Drop a claim so the broker's retry is processed again."""
        self._redis().delete(self.key(event_id))

    def is_claimed(self, event_id: str) -> bool:
        """Whether the id currently has a live claim (diagnostics/tests)."""
        return bool(self._redis().exists(self.key(event_id)))

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
