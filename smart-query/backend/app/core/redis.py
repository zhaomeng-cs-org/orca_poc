"""Redis client, permission-fingerprint cache and refresh-token revocation.

Cache / revocation layout::

    smq:permfp:{user_id}          -> JSON PrincipalSnapshot (TTL, default 300s)
    smq:refresh:revoked:{jti}     -> "1" (TTL = remaining refresh lifetime)
    smq:refresh:cutoff:{user_id}  -> unix ts (TTL = full refresh lifetime)

The snapshot carries the permission fingerprint plus the data needed to
authorize a request without touching PostgreSQL on the hot path. A change to
RBAC (roles, permissions, user status) calls ``invalidate`` so the next request
reloads — the token's ``perm_fp`` claim then no longer matches and the client
refreshes.

Refresh tokens are revocable two ways: per-token (rotation, keyed by ``jti``)
and per-user (password change / disable, via an issuance cutoff timestamp).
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
    username: str
    display_name: str
    is_superuser: bool
    status: str
    perm_fp: str
    permissions: list[str]
    roles: list[str]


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


class RefreshTokenStore:
    """Revocation registry for refresh tokens (fails closed when Redis is down)."""

    def __init__(self, client: Redis, settings: Settings) -> None:
        self._client = client
        self._prefix = f"{settings.redis_key_prefix}:refresh"
        self._token_ttl_seconds = settings.refresh_token_ttl_hours * 3600

    def _revoked_key(self, jti: str) -> str:
        return f"{self._prefix}:revoked:{jti}"

    def _cutoff_key(self, user_id: uuid.UUID) -> str:
        return f"{self._prefix}:cutoff:{user_id}"

    async def revoke(self, jti: str, remaining_seconds: int) -> None:
        ttl = max(1, remaining_seconds)
        await self._client.set(self._revoked_key(jti), "1", ex=ttl)

    async def is_revoked(self, jti: str) -> bool:
        return bool(await self._client.exists(self._revoked_key(jti)))

    async def revoke_all_for_user(self, user_id: uuid.UUID) -> int:
        """Invalidate every refresh token issued for the user so far."""
        import time

        cutoff = int(time.time())
        await self._client.set(self._cutoff_key(user_id), str(cutoff), ex=self._token_ttl_seconds)
        return cutoff

    async def issued_before_cutoff(self, user_id: uuid.UUID, issued_at_ts: int) -> bool:
        raw = await self._client.get(self._cutoff_key(user_id))
        if raw is None:
            return False
        return issued_at_ts <= int(raw)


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
    "RefreshTokenStore",
    "create_redis",
    "ping_redis",
]
