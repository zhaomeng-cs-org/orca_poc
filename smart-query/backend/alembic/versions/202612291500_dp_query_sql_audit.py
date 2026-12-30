"""Audit every turn in dp_query_sql and resolve export SQL from the turn.

Revision ID: 202612291500
Revises: 202612291400
Create Date: 2026-12-29

``dp_query_sql`` becomes one row per turn (``turn_id`` unique): the draft the
model produced, the rewritten statement the safety layer executed, its release
and datasource, the outcome (``ok`` / ``blocked`` / ``failed`` / ``clarify``)
and the principal snapshot that decided visibility at that moment. Blocked
statements keep their draft but are never executed.

``dp_export_task.sql_text`` held client-supplied SQL. It is renamed to
``guarded_sql`` (server-resolved from the turn) and a ``source_sql`` column
carries the turn's draft so export activities can re-guard against the current
snapshot instead of replaying a stored string.

Retention: one row per turn, policy undecided. **M3 does not run a cleanup job**
for ``dp_query_sql``; no scheduled deletion/retention SQL is added here.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "202612291500"
down_revision: str | None = "202612291400"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE_COMMENT = "One row per turn; retention policy undecided, no M3 cleanup job"


def upgrade() -> None:
    # --- dp_query_sql -----------------------------------------------------
    op.add_column("dp_query_sql", sa.Column("draft_sql", sa.Text(), nullable=True))
    op.alter_column("dp_query_sql", "sql_text", new_column_name="rewritten_sql")
    op.alter_column("dp_query_sql", "rewritten_sql", nullable=True)
    op.alter_column("dp_query_sql", "sql_hash", nullable=True)
    op.alter_column(
        "dp_query_sql",
        "status",
        server_default="ok",
        existing_type=sa.String(length=32),
        existing_nullable=False,
    )
    op.add_column("dp_query_sql", sa.Column("release_id", sa.Uuid(), nullable=True))
    op.add_column("dp_query_sql", sa.Column("error_code", sa.String(length=64), nullable=True))
    op.add_column("dp_query_sql", sa.Column("perm_fp", sa.String(length=64), nullable=True))
    op.add_column(
        "dp_query_sql",
        sa.Column(
            "role_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "dp_query_sql",
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_foreign_key(
        op.f("fk_dp_query_sql_release_id_cp_release"),
        "dp_query_sql",
        "cp_release",
        ["release_id"],
        ["release_id"],
        ondelete="SET NULL",
    )
    # One row per turn: the plain index is replaced by a unique constraint.
    op.drop_index(op.f("ix_dp_query_sql_turn_id"), table_name="dp_query_sql")
    op.drop_index(op.f("ix_dp_query_sql_sql_hash"), table_name="dp_query_sql")
    op.create_unique_constraint(
        op.f("uq_dp_query_sql_turn_id"), "dp_query_sql", ["turn_id"]
    )
    op.create_index(
        "ix_dp_query_sql_tenant_created", "dp_query_sql", ["tenant_id", "created_at"]
    )
    op.execute(f"COMMENT ON TABLE dp_query_sql IS '{_TABLE_COMMENT}'")

    # --- dp_export_task ---------------------------------------------------
    op.alter_column("dp_export_task", "sql_text", new_column_name="guarded_sql")
    op.add_column("dp_export_task", sa.Column("source_sql", sa.Text(), nullable=True))
    # Existing rows only ever held one statement; reuse it as the re-guard input.
    op.execute("UPDATE dp_export_task SET source_sql = guarded_sql")
    op.alter_column("dp_export_task", "source_sql", nullable=False)


def downgrade() -> None:
    op.drop_column("dp_export_task", "source_sql")
    op.alter_column("dp_export_task", "guarded_sql", new_column_name="sql_text")

    op.execute("COMMENT ON TABLE dp_query_sql IS NULL")
    op.drop_index("ix_dp_query_sql_tenant_created", table_name="dp_query_sql")
    op.drop_constraint(op.f("uq_dp_query_sql_turn_id"), "dp_query_sql", type_="unique")
    op.create_index(
        op.f("ix_dp_query_sql_sql_hash"), "dp_query_sql", ["sql_hash"], unique=False
    )
    op.create_index(
        op.f("ix_dp_query_sql_turn_id"), "dp_query_sql", ["turn_id"], unique=False
    )
    op.drop_constraint(
        op.f("fk_dp_query_sql_release_id_cp_release"), "dp_query_sql", type_="foreignkey"
    )
    op.drop_column("dp_query_sql", "details")
    op.drop_column("dp_query_sql", "role_snapshot")
    op.drop_column("dp_query_sql", "perm_fp")
    op.drop_column("dp_query_sql", "error_code")
    op.drop_column("dp_query_sql", "release_id")
    op.alter_column(
        "dp_query_sql",
        "status",
        server_default="generated",
        existing_type=sa.String(length=32),
        existing_nullable=False,
    )
    # NULLs would violate the original NOT NULL; a downgraded row keeps an
    # empty string rather than aborting the whole rollback.
    op.execute("UPDATE dp_query_sql SET sql_hash = '' WHERE sql_hash IS NULL")
    op.execute("UPDATE dp_query_sql SET rewritten_sql = '' WHERE rewritten_sql IS NULL")
    op.alter_column("dp_query_sql", "sql_hash", nullable=False)
    op.alter_column("dp_query_sql", "rewritten_sql", nullable=False)
    op.alter_column("dp_query_sql", "rewritten_sql", new_column_name="sql_text")
    op.drop_column("dp_query_sql", "draft_sql")
