"""Add per-turn model usage to the data plane.

Revision ID: 202612291200
Revises: 0009
Create Date: 2026-12-29

The revision id is a UTC timestamp per the M2 migration naming rule; the
branch still descends from the local ``0009_query_turn_clarification`` until
the M1 merge rebases that migration onto the merged chain.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "202612291200"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dp_query_turn",
        sa.Column("usage", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dp_query_turn", "usage")
