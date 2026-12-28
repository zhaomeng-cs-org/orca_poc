"""Authentication use-cases: password login, token issuance and refresh."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    ErrorCode,
    InvalidRefreshTokenError,
    RefreshRevokedError,
    ServiceUnavailableError,
    UnauthorizedError,
)
from app.core.logging import get_logger
from app.core.rbac import build_principal_snapshot
from app.core.redis import PermissionCache, PrincipalSnapshot, RefreshTokenStore
from app.core.security import (
    IssuedToken,
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.models.rbac import Tenant, User

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class AuthTokens:
    access: IssuedToken
    refresh: IssuedToken
    snapshot: PrincipalSnapshot
    user: User
    tenant_code: str


async def authenticate(
    *,
    session: AsyncSession,
    settings: Settings,
    username: str,
    password: str,
    tenant_code: str | None,
) -> User:
    """Verify credentials; all failure modes collapse to one 401.

    ``tenant_code`` is resolved exactly once here (default ``default``) and is
    then carried in the token; there is no header-based tenant switching.
    """
    code = (tenant_code or settings.bootstrap_tenant_code).strip()
    if not code:
        code = settings.bootstrap_tenant_code
    user = await session.scalar(
        select(User)
        .join(Tenant, Tenant.id == User.tenant_id)
        .where(Tenant.code == code, User.username == username.lower().strip())
    )
    if user is None:
        raise UnauthorizedError("Invalid username or password", code=ErrorCode.INVALID_CREDENTIALS)
    # Argon2 is CPU-bound; running it inline blocks the event loop while every
    # queued login holds its DB connection. Hash off-loop so waiters can drain.
    password_ok = await asyncio.to_thread(verify_password, password, user.password_hash)
    if not password_ok:
        raise UnauthorizedError("Invalid username or password", code=ErrorCode.INVALID_CREDENTIALS)
    if user.status != "active":
        raise UnauthorizedError("Account is disabled", code=ErrorCode.PRINCIPAL_DISABLED)

    user.last_login_at = datetime.now(UTC)
    await session.commit()
    return user


async def cache_principal_snapshot(cache: PermissionCache, snapshot: PrincipalSnapshot) -> None:
    """Populate ``smq:permfp:{user_id}``; Redis outage must not block login."""
    try:
        await cache.set(snapshot)
    except RedisError:
        logger.warning("permission_cache_write_failed_on_login", user_id=str(snapshot.user_id))


async def create_token_pair(
    *,
    session: AsyncSession,
    settings: Settings,
    cache: PermissionCache,
    user: User,
) -> AuthTokens:
    """Recompute the permission snapshot, refresh the cache and mint both tokens."""
    tenant = await session.get(Tenant, user.tenant_id)
    if tenant is None:
        raise InvalidRefreshTokenError("Tenant no longer exists")
    snapshot = await build_principal_snapshot(session, user)
    await cache_principal_snapshot(cache, snapshot)
    access = create_access_token(
        settings=settings,
        user_id=user.id,
        tenant_id=user.tenant_id,
        permission_fingerprint=snapshot.perm_fp,
    )
    refresh = create_refresh_token(
        settings=settings,
        user_id=user.id,
        tenant_id=user.tenant_id,
    )
    return AuthTokens(
        access=access,
        refresh=refresh,
        snapshot=snapshot,
        user=user,
        tenant_code=tenant.code,
    )


async def rotate_tokens(
    *,
    session: AsyncSession,
    settings: Settings,
    cache: PermissionCache,
    refresh_store: RefreshTokenStore,
    refresh_token: str,
) -> AuthTokens:
    """Validate a refresh token, revoke it (rotation) and issue a fresh pair.

    The new access token always carries the *current* permission fingerprint, so
    a refresh after an RBAC change unblocks the client instead of looping 401s.
    """
    claims = decode_token(refresh_token, settings, expected_type="refresh")

    try:
        if await refresh_store.is_revoked(claims.jti):
            raise RefreshRevokedError()
        if await refresh_store.issued_before_cutoff(claims.sub, int(claims.iat.timestamp())):
            raise RefreshRevokedError()
    except RedisError as exc:
        # Revocation cannot be verified: fail closed.
        raise ServiceUnavailableError(
            "Refresh token store unavailable", details={"reason": "redis_unreachable"}
        ) from exc

    user = await session.get(User, claims.sub)
    if user is None or user.tenant_id != claims.tenant_id:
        raise InvalidRefreshTokenError()
    if user.status != "active":
        raise UnauthorizedError("Account is disabled", code=ErrorCode.PRINCIPAL_DISABLED)

    remaining = int((claims.exp - datetime.now(UTC)).total_seconds())
    try:
        await refresh_store.revoke(claims.jti, remaining)
    except RedisError as exc:
        raise ServiceUnavailableError(
            "Refresh token store unavailable", details={"reason": "redis_unreachable"}
        ) from exc

    return await create_token_pair(session=session, settings=settings, cache=cache, user=user)


async def revoke_all_sessions(refresh_store: RefreshTokenStore, user_id: uuid.UUID) -> None:
    """Batch-revoke refresh tokens after a password change / user disable."""
    try:
        await refresh_store.revoke_all_for_user(user_id)
    except RedisError:
        logger.warning("refresh_revocation_failed", user_id=str(user_id))
