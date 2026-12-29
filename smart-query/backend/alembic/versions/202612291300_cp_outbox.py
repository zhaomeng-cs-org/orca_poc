"""Add the Tier A transactional outbox.

Revision ID: 202612291300
Revises: 202612291200
Create Date: 2026-12-29

``cp_outbox`` is the M3 Tier A channel: release/semantic state changes insert a
row in the same transaction, and a standalone relay sends it to RocketMQ.
``event_id`` is unique so a retried enqueue cannot create a second event.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "202612291300"
down_revision: str | None = "202612291200"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "cp_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=128), nullable=False),
        sa.Column("event_version", sa.String(length=16), server_default="1", nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed')", name="ck_cp_outbox_status"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["cp_tenant.id"],
            name="fk_cp_outbox_tenant_id_cp_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_cp_outbox"),
        sa.UniqueConstraint("event_id", name="uq_cp_outbox_event_id"),
    )
    op.create_index("ix_cp_outbox_tenant_id", "cp_outbox", ["tenant_id"])
    op.create_index(
        "ix_cp_outbox_status_created_at", "cp_outbox", ["status", "created_at"]
    )
    op.create_index(
        "ix_cp_outbox_status_next_attempt", "cp_outbox", ["status", "next_attempt_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_cp_outbox_status_next_attempt", table_name="cp_outbox")
    op.drop_index("ix_cp_outbox_status_created_at", table_name="cp_outbox")
    op.drop_index("ix_cp_outbox_tenant_id", table_name="cp_outbox")
    op.drop_table("cp_outbox")
