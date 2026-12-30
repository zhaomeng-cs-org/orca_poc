"""Remember the datasource config that was admitted, so edits invalidate it.

Revision ID: 202612301000
Revises: 202612291600
Create Date: 2026-12-30

``cp_datasource.config_fingerprint`` is a SHA-256 of the connection coordinates
(``dialect``, ``host``, ``port``, ``database_name``, ``schema_name``,
``username``, ``secret_ref``) at the moment the server last admitted them:
creation, or a successful saved-datasource probe. Availability compares it with
the row's current coordinates, so a ``PATCH`` that changes any of them takes the
datasource out of the query plane until it is re-probed. Without this, changing
an unverified Doris row to ``dialect=pg`` (only ``datasource:write``) made
``query_available`` true without any probe.

NULL means "row predates this column": availability skips the comparison for
those rows. The service backfills the pre-change value before the first edit, so
an old row is still invalidated by its first connection-coordinate PATCH.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "202612301000"
down_revision: str | None = "202612291600"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cp_datasource",
        sa.Column("config_fingerprint", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("cp_datasource", "config_fingerprint")
