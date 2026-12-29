"""Add per-turn model usage to the data plane.

Revision ID: 202612291200
Revises: 202612291100
Create Date: 2026-12-29

The revision id is a UTC timestamp per the M2 migration naming rule. After the
M1 rebase the chain is ``0009_agent_active_unique`` (M1) ->
``202612291100_query_turn_clarification`` -> this migration, so ``down_revision``
points at the renumbered clarification migration rather than the branch-local
``0009``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "202612291200"
down_revision: str | None = "202612291100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dp_query_turn",
        sa.Column("usage", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dp_query_turn", "usage")
