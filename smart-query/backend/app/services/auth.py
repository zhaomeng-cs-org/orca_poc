"""Authentication use-cases (M0: password login only)."""

from __future__ import annotations

from datetime import UTC, datetime

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import ErrorCode, UnauthorizedError
from app.core.logging import get_logger
from app.core.redis import PermissionCache, PrincipalSnapshot
from app.core.security import verify_password
from app.models.rbac import Tenant, User

logger = get_logger(__name__)


async def authenticate(
    *,
    session: AsyncSession,
    settings: Settings,
    email: str,
    password: str,
    tenant_code: str | None,
) -> User:
    """Verify credentials; all failure modes collapse to one 401."""
    code = tenant_code or settings.bootstrap_tenant_code
    user = await session.scalar(
        select(User)
        .join(Tenant, Tenant.id == User.tenant_id)
        .where(Tenant.code == code, User.email == email.lower().strip())
    )
    if user is None or not verify_password(password, user.password_hash):
        raise UnauthorizedError("Invalid email or password", code=ErrorCode.INVALID_CREDENTIALS)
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
