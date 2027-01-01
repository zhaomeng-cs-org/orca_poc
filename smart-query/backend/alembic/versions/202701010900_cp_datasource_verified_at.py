"""Remember when a datasource last passed verification.

Revision ID: 202701010900
Revises: 202612301000
Create Date: 2027-01-01

``cp_datasource.verified_at`` records the last moment every smoke check passed
(POST /datasources/{id}/verify, datasource:write permission). It is the
server-computed ``verified_at`` exposed by DatasourceRead and the verification
response; it is distinct from ``last_tested_at`` (any probe result) and is NULL
until a verification run promotes the row to ``verified``. PG keeps its current
default-verified availability; Doris becomes query-available only after a
real-instance verification sets this and ``verification_status='verified'``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "202701010900"
down_revision: str | None = "202612301000"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cp_datasource",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("cp_datasource", "verified_at")
