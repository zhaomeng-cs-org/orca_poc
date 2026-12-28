"""JWT principal resolution and ``require_permission`` dependency."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import (
    ErrorCode,
    ForbiddenError,
    InvalidTokenError,
    PermissionCacheUnavailableError,
    PermissionsChangedError,
    UnauthorizedError,
)
from app.core.logging import get_logger
from app.core.permissions import permission_fingerprint
from app.core.redis import PermissionCache, PrincipalSnapshot, RedisError
from app.core.security import decode_token
from app.models.rbac import Permission, Role, RolePermission, User, UserRole

logger = get_logger(__name__)

bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token")

ACTIVE_STATUS = "active"


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    username: str
    display_name: str
    is_superuser: bool
    status: str
    perm_fp: str
    permissions: frozenset[str]
    roles: frozenset[str]
    jti: str

    def has_permission(self, code: str) -> bool:
        return self.is_superuser or code in self.permissions


async def load_permission_codes(session: AsyncSession, user: User) -> list[str]:
    """Return actionable permission codes for ``user`` (superusers get all)."""
    if user.is_superuser:
        stmt = select(Permission.code).where(Permission.tenant_id == user.tenant_id)
    else:
        stmt = (
            select(Permission.code)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .join(Role, Role.id == RolePermission.role_id)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(
                UserRole.user_id == user.id,
                Permission.tenant_id == user.tenant_id,
                Role.tenant_id == user.tenant_id,
            )
        )
    rows = await session.scalars(stmt)
    return sorted(set(rows.all()))


async def load_role_codes(session: AsyncSession, user: User) -> list[str]:
    rows = await session.scalars(
        select(Role.code)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user.id, Role.tenant_id == user.tenant_id)
    )
    return sorted(set(rows.all()))


async def build_principal_snapshot(session: AsyncSession, user: User) -> PrincipalSnapshot:
    codes = await load_permission_codes(session, user)
    roles = await load_role_codes(session, user)
    return PrincipalSnapshot(
        user_id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        username=user.username,
        display_name=user.display_name,
        is_superuser=user.is_superuser,
        status=user.status,
        perm_fp=permission_fingerprint(codes),
        permissions=codes,
        roles=roles,
    )


async def load_principal_snapshot(
    session: AsyncSession, user_id: uuid.UUID
) -> PrincipalSnapshot | None:
    user = await session.get(User, user_id)
    if user is None:
        return None
    return await build_principal_snapshot(session, user)


async def refresh_principal_cache(
    session: AsyncSession, cache: PermissionCache, user_id: uuid.UUID
) -> PrincipalSnapshot | None:
    """Reload from DB and rewrite the cache; Redis failure is logged, not fatal."""
    snapshot = await load_principal_snapshot(session, user_id)
    if snapshot is not None:
        try:
            await cache.set(snapshot)
        except RedisError:
            logger.warning("permission_cache_write_failed", user_id=str(user_id))
    return snapshot


async def invalidate_permissions(cache: PermissionCache, user_id: uuid.UUID) -> None:
    """Call after any RBAC/role/user-status mutation for ``user_id``."""
    try:
        await cache.invalidate(user_id)
    except RedisError:
        # TTL bounds staleness; the next successful request refreshes the key.
        logger.warning("permission_cache_invalidate_failed", user_id=str(user_id))


async def _resolve_snapshot(
    *,
    request: Request,
    session: AsyncSession,
    user_id: uuid.UUID,
) -> PrincipalSnapshot:
    settings = request.app.state.settings
    cache: PermissionCache = request.app.state.permission_cache
    try:
        snapshot = await cache.get(user_id)
        if snapshot is None:
            snapshot = await load_principal_snapshot(session, user_id)
            if snapshot is None:
                raise InvalidTokenError("Principal no longer exists")
            await cache.set(snapshot)
        return snapshot
    except RedisError as exc:
        if settings.rbac_fingerprint_mode == "strict":
            raise PermissionCacheUnavailableError(
                details={"reason": "redis_unreachable", "mode": "strict"}
            ) from exc
        logger.warning(
            "permission_cache_degraded", user_id=str(user_id), reason="redis_unreachable"
        )
        snapshot = await load_principal_snapshot(session, user_id)
        if snapshot is None:
            raise InvalidTokenError("Principal no longer exists") from exc
        return snapshot


async def get_current_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing bearer token")

    settings = request.app.state.settings
    claims = decode_token(credentials.credentials, settings, expected_type="access")
    snapshot = await _resolve_snapshot(request=request, session=session, user_id=claims.sub)

    if snapshot.tenant_id != claims.tenant_id:
        raise InvalidTokenError("Token tenant mismatch")
    if snapshot.status != ACTIVE_STATUS:
        raise UnauthorizedError("Principal is disabled", code=ErrorCode.PRINCIPAL_DISABLED)
    if snapshot.perm_fp != claims.perm_fp:
        raise PermissionsChangedError()

    return Principal(
        user_id=snapshot.user_id,
        tenant_id=snapshot.tenant_id,
        email=snapshot.email,
        username=snapshot.username,
        display_name=snapshot.display_name,
        is_superuser=snapshot.is_superuser,
        status=snapshot.status,
        perm_fp=snapshot.perm_fp,
        permissions=frozenset(snapshot.permissions),
        roles=frozenset(snapshot.roles),
        jti=claims.jti,
    )


CurrentPrincipal = Annotated[Principal, Depends(get_current_principal)]
PermissionChecker = Callable[..., Awaitable[Principal]]


def require_permission(code: str) -> PermissionChecker:
    """FastAPI dependency factory enforcing a single permission point."""

    async def dependency(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        if not principal.has_permission(code):
            raise ForbiddenError(
                "Permission denied",
                details={"required_permission": code},
            )
        return principal

    return dependency


def require_any_permission(codes: tuple[str, ...]) -> PermissionChecker:
    """Allow any one of ``codes``; report all accepted codes on denial."""

    async def dependency(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        if not any(principal.has_permission(code) for code in codes):
            raise ForbiddenError(
                "Permission denied",
                details={"required_permission": "|".join(codes)},
            )
        return principal

    return dependency
