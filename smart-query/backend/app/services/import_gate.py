"""Concurrency gate for the heavyweight semantic import endpoint.

Imports parse a whole YAML/CSV bundle and write it in one transaction, so two
imports of the same model can deadlock or spend a connection each. The gate is
Redis-backed because the admin service may run more than one process:

* one lock per ``(tenant, model)``: a second import gets 409 ``SMQ-SEM-002``
  with ``reason=import_in_progress`` and the ``model_id``;
* one counting semaphore across the instance fleet (``SMQ_IMPORT_MAX_CONCURRENCY``,
  default 4): over the limit gets 429 ``SMQ-SYS-002``, so clients can back off
  and retry.

Both leases expire, so a crashed worker does not block imports forever.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from typing import Any, cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.errors import (
    ImportConcurrencyLimitError,
    SemanticConflictError,
    ServiceUnavailableError,
)
from app.core.logging import get_logger

logger = get_logger(__name__)

# KEYS: lock, ARGV: token
_RELEASE_LOCK = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

# KEYS: sorted set, ARGV: token, limit, now_ms, lease_ms
_ACQUIRE_SLOT = """
local key = KEYS[1]
local token = ARGV[1]
local limit = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local lease = tonumber(ARGV[4])
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - lease)
if redis.call('ZCARD', key) >= limit then
  return 0
end
redis.call('ZADD', key, now, token)
redis.call('PEXPIRE', key, lease)
return 1
"""


class ImportGate:
    def __init__(self, redis: Redis, settings: Settings) -> None:
        self._redis = redis
        self._prefix = f"{settings.redis_key_prefix}:import"
        self._max_concurrency = max(1, int(settings.import_max_concurrency))
        self._lease_seconds = max(1, int(settings.import_lock_ttl_seconds))

    @asynccontextmanager
    async def hold(self, tenant_id: uuid.UUID, model_id: uuid.UUID) -> AsyncIterator[None]:
        token = uuid.uuid4().hex
        lock_key = f"{self._prefix}:lock:{tenant_id}:{model_id}"
        slot_key = f"{self._prefix}:semaphore"
        lease_ms = self._lease_seconds * 1000

        try:
            acquired = await cast(
                Awaitable[Any],
                self._redis.set(lock_key, token, nx=True, ex=self._lease_seconds),
            )
        except RedisError as exc:
            logger.error("import_gate_redis_unavailable", error=str(exc))
            raise ServiceUnavailableError(
                "Import concurrency gate unavailable",
                details={"reason": "import_gate_unavailable", "retryable": True},
            ) from exc
        if not acquired:
            raise SemanticConflictError(
                "Import already in progress for this semantic model",
                details={
                    "reason": "import_in_progress",
                    "model_id": str(model_id),
                    "retryable": True,
                },
            )

        slot_held = False
        try:
            try:
                slot_held = bool(
                    await cast(
                        Awaitable[Any],
                        self._redis.eval(
                            _ACQUIRE_SLOT,
                            1,
                            slot_key,
                            token,
                            str(self._max_concurrency),
                            str(int(time.time() * 1000)),
                            str(lease_ms),
                        ),
                    )
                )
            except RedisError as exc:
                logger.error("import_gate_redis_unavailable", error=str(exc))
                raise ServiceUnavailableError(
                    "Import concurrency gate unavailable",
                    details={"reason": "import_gate_unavailable", "retryable": True},
                ) from exc
            if not slot_held:
                raise ImportConcurrencyLimitError(
                    details={
                        "reason": "import_concurrency_limit",
                        "max_concurrency": self._max_concurrency,
                        "retryable": True,
                    }
                )
            yield
        finally:
            try:
                if slot_held:
                    await self._redis.zrem(slot_key, token)
                await cast(
                    Awaitable[Any],
                    self._redis.eval(_RELEASE_LOCK, 1, lock_key, token),
                )
            except RedisError as exc:
                # The leases expire; a failed release must not mask the import
                # result or turn a completed import into an error.
                logger.warning("import_gate_release_failed", error=str(exc))


__all__ = ["ImportGate"]
