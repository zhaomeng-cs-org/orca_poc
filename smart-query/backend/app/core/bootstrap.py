"""Startup seed: default tenant, permission catalogue, super-admin user."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.permissions import DEFAULT_PERMISSIONS
from app.core.security import hash_password
from app.models.rbac import Permission, Role, RolePermission, Tenant, User, UserRole

logger = get_logger(__name__)

SUPER_ADMIN_ROLE_CODE = "super_admin"


@dataclass(frozen=True, slots=True)
class SeedSummary:
    tenant_id: str
    admin_user_id: str
    permissions_created: int
    user_created: bool
    role_created: bool


async def seed_defaults(settings: Settings, session: AsyncSession) -> SeedSummary:
    """Idempotent bootstrap; safe to run on every admin-svc start."""
    tenant = await session.scalar(
        select(Tenant).where(Tenant.code == settings.bootstrap_tenant_code)
    )
    if tenant is None:
        tenant = Tenant(
            code=settings.bootstrap_tenant_code,
            name=settings.bootstrap_tenant_name,
        )
        session.add(tenant)
        await session.flush()

    existing_permissions = {
        perm.code: perm
        for perm in await session.scalars(
            select(Permission).where(Permission.tenant_id == tenant.id)
        )
    }
    created_permissions = 0
    for definition in DEFAULT_PERMISSIONS:
        permission = existing_permissions.get(definition.code)
        if permission is None:
            permission = Permission(
                tenant_id=tenant.id,
                code=definition.code,
                name=definition.name,
                description=definition.description,
                resource_type=definition.resource_type,
                action=definition.action,
            )
            session.add(permission)
            existing_permissions[definition.code] = permission
            created_permissions += 1
        else:
            # Idempotent upsert: keep metadata aligned with the catalogue.
            permission.name = definition.name
            permission.description = definition.description
            permission.resource_type = definition.resource_type
            permission.action = definition.action
    await session.flush()

    role = await session.scalar(
        select(Role).where(Role.tenant_id == tenant.id, Role.code == SUPER_ADMIN_ROLE_CODE)
    )
    role_created = False
    if role is None:
        role = Role(
            tenant_id=tenant.id,
            code=SUPER_ADMIN_ROLE_CODE,
            name="超级管理员",
            description="M0 bootstrap role holding every permission point",
            is_system=True,
        )
        session.add(role)
        await session.flush()
        role_created = True

    linked = set(
        await session.scalars(
            select(RolePermission.permission_id).where(RolePermission.role_id == role.id)
        )
    )
    for permission in existing_permissions.values():
        if permission.id not in linked:
            session.add(
                RolePermission(
                    tenant_id=tenant.id,
                    role_id=role.id,
                    permission_id=permission.id,
                )
            )

    admin = await session.scalar(
        select(User).where(
            User.tenant_id == tenant.id, User.username == settings.bootstrap_admin_email
        )
    )
    user_created = False
    if admin is None:
        admin = User(
            tenant_id=tenant.id,
            email=settings.bootstrap_admin_email,
            username=settings.bootstrap_admin_email,
            display_name=settings.bootstrap_admin_display_name,
            password_hash=hash_password(settings.bootstrap_admin_password.get_secret_value()),
            is_superuser=True,
        )
        session.add(admin)
        await session.flush()
        user_created = True
        session.add(UserRole(tenant_id=tenant.id, user_id=admin.id, role_id=role.id))

    await session.commit()

    summary = SeedSummary(
        tenant_id=str(tenant.id),
        admin_user_id=str(admin.id),
        permissions_created=created_permissions,
        user_created=user_created,
        role_created=role_created,
    )
    logger.info("bootstrap_seed_completed", **asdict(summary))
    return summary
