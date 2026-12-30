"""Add the data-plane export task table.

Revision ID: 202612291400
Revises: 202612291300
Create Date: 2026-12-29

``dp_export_task`` records one CSV export job: the guarded SQL, the release it
came from, page progress and the final object key. Temporal owns the workflow;
this table is the API's polling surface and survives worker restarts (a task is
rerun as a whole — there is no resume).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "202612291400"
down_revision: str | None = "202612291300"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dp_export_task",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("turn_id", sa.Uuid(), nullable=True),
        sa.Column("release_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("format", sa.String(length=8), server_default="csv", nullable=False),
        sa.Column("page_size", sa.Integer(), server_default=sa.text("1000"), nullable=False),
        sa.Column("sql_text", sa.Text(), nullable=False),
        sa.Column("sql_ir_hash", sa.String(length=64), nullable=False),
        sa.Column("dialect", sa.String(length=32), server_default="pg", nullable=False),
        sa.Column("pages_total", sa.Integer(), nullable=True),
        sa.Column("pages_done", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("bytes", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("temporal_workflow_id", sa.String(length=255), nullable=True),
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
            "status IN ('pending', 'running', 'succeeded', 'failed')",
            name="ck_dp_export_task_status",
        ),
        sa.CheckConstraint("format IN ('csv')", name="ck_dp_export_task_format"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["cp_tenant.id"],
            name="fk_dp_export_task_tenant_id_cp_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["cp_user.id"],
            name="fk_dp_export_task_user_id_cp_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["dp_query_session.id"],
            name="fk_dp_export_task_session_id_dp_query_session",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["turn_id"],
            ["dp_query_turn.id"],
            name="fk_dp_export_task_turn_id_dp_query_turn",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["release_id"],
            ["cp_release.release_id"],
            name="fk_dp_export_task_release_id_cp_release",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_dp_export_task"),
    )
    op.create_index("ix_dp_export_task_tenant_id", "dp_export_task", ["tenant_id"])
    op.create_index("ix_dp_export_task_user_id", "dp_export_task", ["user_id"])
    op.create_index("ix_dp_export_task_turn_id", "dp_export_task", ["turn_id"])
    op.create_index(
        "ix_dp_export_task_tenant_created", "dp_export_task", ["tenant_id", "created_at"]
    )
    op.create_index("ix_dp_export_task_status_updated", "dp_export_task", ["status", "updated_at"])


def downgrade() -> None:
    op.drop_index("ix_dp_export_task_status_updated", table_name="dp_export_task")
    op.drop_index("ix_dp_export_task_tenant_created", table_name="dp_export_task")
    op.drop_index("ix_dp_export_task_turn_id", table_name="dp_export_task")
    op.drop_index("ix_dp_export_task_user_id", table_name="dp_export_task")
    op.drop_index("ix_dp_export_task_tenant_id", table_name="dp_export_task")
    op.drop_table("dp_export_task")
