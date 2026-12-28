"""Quota policy CRUD and effective-cap resolution (no metering)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import QuotaConflictError, QuotaNotFoundError
from app.models.query import QuotaPolicy
from app.models.rbac import Role, Tenant, User, UserRole
from app.schemas.quota import (
    EffectiveQuota,
    EffectiveQuotaRead,
    EffectiveQuotaSource,
    QuotaPeriod,
    QuotaPolicyCreate,
    QuotaPolicyUpdate,
)

_CAP_FIELDS = ("max_queries", "max_rows", "max_runtime_ms", "max_llm_tokens")


@dataclass(frozen=True, slots=True)
class QuotaPage:
    items: list[QuotaPolicy]
    total: int
    limit: int
    offset: int


def _not_found() -> QuotaNotFoundError:
    return QuotaNotFoundError("Quota policy not found", details={"reason": "quota_not_found"})


def _conflict() -> QuotaConflictError:
    return QuotaConflictError(
        "Quota policy already exists for this subject and period",
        details={"reason": "duplicate_quota_subject"},
    )


async def _commit(session: AsyncSession) -> None:
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise _conflict() from None


def _scope_id_of(subject_type: str, subject_key: str) -> uuid.UUID | None:
    """Only tenant/user subjects carry a uuid entity id; roles are codes."""
    if subject_type in {"tenant", "user"}:
        return uuid.UUID(subject_key)
    return None


async def _canonical_subject(
    session: AsyncSession, tenant_id: uuid.UUID, subject_type: str, subject_key: str
) -> str:
    if subject_type == "tenant":
        tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
        if subject_key in {str(tenant_id), tenant.code if tenant else ""}:
            return str(tenant_id)
        raise QuotaNotFoundError(
            "Tenant subject not found", details={"reason": "subject_not_found"}
        )
    if subject_type == "user":
        try:
            user_id = uuid.UUID(subject_key)
        except ValueError:
            raise QuotaNotFoundError(
                "User subject not found", details={"reason": "subject_not_found"}
            ) from None
        user = await session.scalar(
            select(User).where(User.tenant_id == tenant_id, User.id == user_id)
        )
        if user is None:
            raise QuotaNotFoundError(
                "User subject not found", details={"reason": "subject_not_found"}
            )
        return str(user.id)
    role = await session.scalar(
        select(Role).where(Role.tenant_id == tenant_id, Role.code == subject_key)
    )
    if role is None:
        raise QuotaNotFoundError("Role subject not found", details={"reason": "subject_not_found"})
    return role.code


async def list_policies(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    subject_type: str | None = None,
) -> QuotaPage:
    conditions = [QuotaPolicy.tenant_id == tenant_id]
    if subject_type is not None:
        conditions.append(QuotaPolicy.subject_type == subject_type)
    total = await session.scalar(select(func.count()).select_from(QuotaPolicy).where(*conditions))
    rows = await session.scalars(
        select(QuotaPolicy)
        .where(*conditions)
        .order_by(QuotaPolicy.subject_type, QuotaPolicy.subject_key)
        .limit(limit)
        .offset(offset)
    )
    return QuotaPage(list(rows.all()), int(total or 0), limit, offset)


async def get_policy(
    session: AsyncSession, tenant_id: uuid.UUID, policy_id: uuid.UUID
) -> QuotaPolicy:
    policy = await session.scalar(
        select(QuotaPolicy).where(QuotaPolicy.tenant_id == tenant_id, QuotaPolicy.id == policy_id)
    )
    if policy is None:
        raise _not_found()
    return policy


async def create_policy(
    session: AsyncSession, tenant_id: uuid.UUID, payload: QuotaPolicyCreate
) -> QuotaPolicy:
    subject_key = await _canonical_subject(
        session, tenant_id, payload.subject_type, payload.subject_key
    )
    policy = QuotaPolicy(
        tenant_id=tenant_id,
        subject_type=payload.subject_type,
        subject_key=subject_key,
        scope_id=_scope_id_of(payload.subject_type, subject_key),
        period=payload.period,
        max_queries=payload.max_queries,
        max_rows=payload.max_rows,
        max_runtime_ms=payload.max_runtime_ms,
        max_llm_tokens=payload.max_llm_tokens,
        is_active=payload.is_active,
    )
    session.add(policy)
    await _commit(session)
    await session.refresh(policy)
    return policy


async def update_policy(
    session: AsyncSession, policy: QuotaPolicy, payload: QuotaPolicyUpdate
) -> QuotaPolicy:
    changes: dict[str, Any] = payload.model_dump(exclude_unset=True)
    if "subject_key" in changes:
        changes["subject_key"] = await _canonical_subject(
            session, policy.tenant_id, policy.subject_type, changes["subject_key"]
        )
        changes["scope_id"] = _scope_id_of(policy.subject_type, changes["subject_key"])
    for field, value in changes.items():
        setattr(policy, field, value)
    await _commit(session)
    await session.refresh(policy)
    return policy


async def delete_policy(session: AsyncSession, policy: QuotaPolicy) -> None:
    await session.delete(policy)
    await _commit(session)


# --------------------------------------------------------------------------
# effective limits
# --------------------------------------------------------------------------
async def _role_keys_of(
    session: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID
) -> list[str]:
    rows = await session.scalars(
        select(Role.code)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.tenant_id == tenant_id, UserRole.user_id == user_id)
        .order_by(Role.code)
    )
    return list(rows.all())


async def effective_quota(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None,
    role_keys: list[str],
    period: QuotaPeriod,
) -> EffectiveQuotaRead:
    keys = sorted(set(role_keys))
    if user_id is not None:
        user = await session.scalar(
            select(User).where(User.tenant_id == tenant_id, User.id == user_id)
        )
        if user is None:
            raise QuotaNotFoundError("User not found", details={"reason": "user_not_found"})
        if not keys:
            keys = await _role_keys_of(session, tenant_id, user_id)
        keys = sorted(set(keys))

    conditions = [
        QuotaPolicy.tenant_id == tenant_id,
        QuotaPolicy.period == period,
        QuotaPolicy.is_active.is_(True),
    ]
    rows = list(
        (
            await session.scalars(
                select(QuotaPolicy).where(*conditions).order_by(QuotaPolicy.created_at)
            )
        ).all()
    )
    tenant_policy = next((row for row in rows if row.subject_type == "tenant"), None)
    user_policy = (
        next(
            (row for row in rows if row.subject_type == "user" and row.subject_key == str(user_id)),
            None,
        )
        if user_id is not None
        else None
    )
    role_policies = [row for row in rows if row.subject_type == "role" and row.subject_key in keys]

    effective = EffectiveQuota(
        max_queries=None, max_rows=None, max_runtime_ms=None, max_llm_tokens=None
    )
    source = EffectiveQuotaSource(
        max_queries="none", max_rows="none", max_runtime_ms="none", max_llm_tokens="none"
    )

    def apply(policy: QuotaPolicy, label: str) -> None:
        for field in _CAP_FIELDS:
            value = getattr(policy, field)
            if value is None:
                continue
            setattr(effective, field, value)
            setattr(source, field, label)

    if tenant_policy is not None:
        apply(tenant_policy, f"tenant:{tenant_id}")
    if role_policies:
        # Multiple roles are merged most-restrictively, then override tenant.
        role_effective = EffectiveQuota(
            max_queries=None, max_rows=None, max_runtime_ms=None, max_llm_tokens=None
        )
        role_source = EffectiveQuotaSource(
            max_queries="none", max_rows="none", max_runtime_ms="none", max_llm_tokens="none"
        )
        for policy in role_policies:
            label = f"role:{policy.subject_key}"
            for field in _CAP_FIELDS:
                value = getattr(policy, field)
                if value is None:
                    continue
                current = getattr(role_effective, field)
                if current is None or value < current:
                    setattr(role_effective, field, value)
                    setattr(role_source, field, label)
        for field in _CAP_FIELDS:
            value = getattr(role_effective, field)
            if value is not None:
                setattr(effective, field, value)
                setattr(source, field, getattr(role_source, field))
    if user_policy is not None:
        apply(user_policy, f"user:{user_policy.subject_key}")

    return EffectiveQuotaRead(
        user_id=user_id,
        role_keys=keys,
        period=period,
        effective=effective,
        source=source,
    )
