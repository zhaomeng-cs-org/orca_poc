"""Revision 9 — at most one active agent version per (tenant, name).

Publishing is serialised by an advisory transaction lock in the service; this
partial unique index is the last-line invariant, not the concurrency control.
Any pre-existing duplicate active rows are collapsed to the newest version
before the index is created.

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
    # Defensive cleanup: keep only the newest active row per (tenant, name).
    op.execute(
        "UPDATE cp_agent_config AS older SET status = 'archived' "
        "FROM cp_agent_config AS newer "
        "WHERE older.tenant_id = newer.tenant_id AND older.name = newer.name "
        "AND older.status = 'active' AND newer.status = 'active' "
        "AND older.version < newer.version"
    )
    op.create_index(
        "uq_cp_agent_config_active_name",
        "cp_agent_config",
        ["tenant_id", "name"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    op.drop_index("uq_cp_agent_config_active_name", table_name="cp_agent_config")
