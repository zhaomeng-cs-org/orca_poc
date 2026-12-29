"""Tier A transactional outbox.

Rows are inserted in the same transaction as the state change they announce
(``cp.release.activated`` / ``cp.agent.activated`` / ``cp.semantic.changed``). A separate relay polls
pending rows and only marks them ``sent`` after the broker acknowledges; a
successful business commit therefore never loses the event, and a failed send
never rolls back the business state.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text, Uuid, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDPrimaryKeyMixin


class OutboxEvent(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_outbox"
    __table_args__ = (
        Index("ix_cp_outbox_status_created_at", "status", "created_at"),
        Index("ix_cp_outbox_status_next_attempt", "status", "next_attempt_at"),
        CheckConstraint("status IN ('pending', 'sent', 'failed')", name="ck_cp_outbox_status"),
    )

    # Idempotency key shared with the consumer-side dedup store
    # (``smq:mq:dedup:{event_id}``). A repeated enqueue of the same business
    # event must reuse this value instead of inserting a second row.
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    event_version: Mapped[str] = mapped_column(String(16), nullable=False, server_default="1")
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
