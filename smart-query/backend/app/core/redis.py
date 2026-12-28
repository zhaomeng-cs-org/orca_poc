"""Redis client and the permission-fingerprint cache.

Cache layout::

    smq:permfp:{user_id} -> JSON PrincipalSnapshot (TTL, default 300s)

The snapshot carries the permission fingerprint plus the data needed to
authorize a request without touching PostgreSQL on the hot path. A change to
RBAC (roles, permissions, user status) calls ``invalidate`` so the next request
reloads — the token's ``perm_fp`` claim then no longer matches and the caller is
forced to re-authenticate.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings


class PrincipalSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    display_name: str
    is_superuser: bool
    status: str
    perm_fp: str
    permissions: list[str]


def create_redis(settings: Settings) -> Redis:
    return Redis.from_url(  # type: ignore[no-any-return]
        settings.redis_url,
        decode_responses=True,
        socket_timeout=settings.redis_socket_timeout_seconds,
        socket_connect_timeout=settings.redis_socket_timeout_seconds,
        health_check_interval=30,
    )


async def ping_redis(client: Redis, *, timeout_seconds: float) -> bool:
    import asyncio

    try:
        await asyncio.wait_for(client.ping(), timeout=timeout_seconds)
    except (RedisError, TimeoutError, OSError):
        return False
    return True


class PermissionCache:
    """Thin typed wrapper around the Redis principal snapshot."""

    def __init__(self, client: Redis, settings: Settings) -> None:
        self._client = client
        self._ttl = settings.redis_perm_ttl_seconds
        self._prefix = f"{settings.redis_key_prefix}:permfp"

    def key(self, user_id: uuid.UUID) -> str:
        return f"{self._prefix}:{user_id}"

    async def get(self, user_id: uuid.UUID) -> PrincipalSnapshot | None:
        raw = await self._client.get(self.key(user_id))
        if raw is None:
            return None
        return PrincipalSnapshot.model_validate_json(raw)

    async def set(self, snapshot: PrincipalSnapshot) -> None:
        await self._client.set(
            self.key(snapshot.user_id),
            snapshot.model_dump_json(),
            ex=self._ttl,
        )

    async def invalidate(self, user_id: uuid.UUID) -> None:
        await self._client.delete(self.key(user_id))

    async def invalidate_all(self, user_ids: list[uuid.UUID]) -> None:
        if not user_ids:
            return
        await self._client.delete(*(self.key(uid) for uid in user_ids))

    async def reset(self) -> None:
        """Drop every fingerprint entry (used by tests and RBAC bulk changes)."""
        async for key in self._client.scan_iter(match=f"{self._prefix}:*"):
            await self._client.delete(key)

    async def close(self) -> None:
        await self._client.aclose()


__all__ = [
    "PermissionCache",
    "PrincipalSnapshot",
    "RedisError",
    "create_redis",
    "ping_redis",
]
