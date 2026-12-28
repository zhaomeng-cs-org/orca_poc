"""Declarative base and shared column mixins."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.core.db import Base

__all__ = ["Base", "JsonObject", "TenantMixin", "TimestampMixin", "UUIDPrimaryKeyMixin"]

# Convenience alias for JSONB object columns (M0 schema uses JSONB throughout).
JsonObject = dict[str, Any]


class UUIDPrimaryKeyMixin:
    """UUID surrogate key (application-side generation, DB-agnostic)."""

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class TenantMixin:
    """Every business table carries ``tenant_id`` (cp_tenant itself excepted)."""

    @declared_attr
    @classmethod
    def tenant_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(
            Uuid,
            ForeignKey("cp_tenant.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )


def jsonb_column(*, nullable: bool = False, default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=nullable, server_default=default)
