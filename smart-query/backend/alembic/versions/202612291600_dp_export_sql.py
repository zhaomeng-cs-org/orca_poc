"""Record export re-guards and append one audit row per executed page.

Revision ID: 202612291600
Revises: 202612291500
Create Date: 2026-12-29

``dp_export_task`` gains ``re_guarded`` / ``policy_diff``: the export re-runs
the safety layer against the *current* release snapshot, and the API exposes
whether that produced a different statement than the turn's audited
``rewritten_sql``. A difference never rejects the export.

``dp_export_sql`` is append-only — one row per execution attempt of a page,
including failed pages. ``executed_sql`` is the exact statement passed to the
adapter (pagination wrapper included), so the audit proves what ran rather than
what was intended. ``export_id`` is RESTRICT because a task with audit rows must
not disappear; ``turn_id`` is SET NULL. Retention is undecided: **M3 does not
run a cleanup job** for this table.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "202612291600"
down_revision: str | None = "202612291500"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_COMMENT = (
    "Append-only export page audit; M3 has no cleanup job (retention policy undecided)"
)


def upgrade() -> None:
    op.add_column(
        "dp_export_task",
        sa.Column(
            "re_guarded",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "dp_export_task",
        sa.Column(
            "policy_diff",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )

    op.create_table(
        "dp_export_sql",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("export_id", sa.Uuid(), nullable=True),
        sa.Column("turn_id", sa.Uuid(), nullable=True),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("executed_sql", sa.Text(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column(
            "executed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "re_guarded",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "policy_diff",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["cp_tenant.id"],
            name="fk_dp_export_sql_tenant_id_cp_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["export_id"],
            ["dp_export_task.id"],
            name="fk_dp_export_sql_export_id_dp_export_task",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["turn_id"],
            ["dp_query_turn.id"],
            name="fk_dp_export_sql_turn_id_dp_query_turn",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_dp_export_sql"),
    )
    op.create_index("ix_dp_export_sql_tenant_id", "dp_export_sql", ["tenant_id"])
    op.create_index(
        "ix_dp_export_sql_export_page", "dp_export_sql", ["export_id", "page_no"]
    )
    op.create_index(
        "ix_dp_export_sql_tenant_executed", "dp_export_sql", ["tenant_id", "executed_at"]
    )
    op.execute(f"COMMENT ON TABLE dp_export_sql IS '{_TABLE_COMMENT}'")


def downgrade() -> None:
    op.execute("COMMENT ON TABLE dp_export_sql IS NULL")
    op.drop_index("ix_dp_export_sql_tenant_executed", table_name="dp_export_sql")
    op.drop_index("ix_dp_export_sql_export_page", table_name="dp_export_sql")
    op.drop_index("ix_dp_export_sql_tenant_id", table_name="dp_export_sql")
    op.drop_table("dp_export_sql")
    op.drop_column("dp_export_task", "policy_diff")
    op.drop_column("dp_export_task", "re_guarded")
