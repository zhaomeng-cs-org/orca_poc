"""Revision 9 — data-plane clarification storage and quota scan index.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009"
down_revision: str | None = "0008"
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
