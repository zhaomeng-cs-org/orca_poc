"""Revision 5 — dedicated ``cp_user.username`` login identifier.

M0 used the email address as the login identifier. M1 makes the login
identifier a first-class ``username`` column while keeping the email address
for display/notification:

* add ``username`` and backfill it from ``email`` (they are the same value for
  every M0 user);
* enforce NOT NULL and a per-tenant unique constraint, so ``username`` is the
  unique login identifier;
* ``email`` was already NOT NULL and carries the per-tenant unique constraint
  ``uq_cp_user_tenant_id_email`` from revision 0001 — the unique index
  requirement is therefore already satisfied; no duplicate index is created.

Downgrade drops the username constraint and column. Email data is untouched.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("cp_user", sa.Column("username", sa.String(length=128), nullable=True))
    op.execute("UPDATE cp_user SET username = email WHERE username IS NULL")
    op.alter_column("cp_user", "username", nullable=False)
    op.create_unique_constraint(
        op.f("uq_cp_user_tenant_id_username"), "cp_user", ["tenant_id", "username"]
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("uq_cp_user_tenant_id_username"), "cp_user", type_="unique"
    )
    op.drop_column("cp_user", "username")
