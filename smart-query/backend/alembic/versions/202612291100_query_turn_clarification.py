"""Data-plane clarification storage and quota scan index.

Renumbered from the branch-local ``0009`` to a UTC timestamp so the M2 chain
can descend from M1's ``0009_agent_active_unique`` after the rebase. This
migration is the first M2 migration on the merged chain; ``down_revision``
points at M1's ``0009_agent_active_unique``.

Revision ID: 202612291100
Revises: 0009
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "202612291100"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("dp_query_turn", sa.Column("clarification", sa.Text(), nullable=True))
    op.create_index(
        op.f("ix_dp_query_turn_tenant_id_created_at"),
        "dp_query_turn",
        ["tenant_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_dp_query_turn_tenant_id_created_at"), table_name="dp_query_turn")
    op.drop_column("dp_query_turn", "clarification")
