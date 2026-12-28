"""Revision 6 — structured datasource registration fields.

0002 introduced ``cp_datasource`` as a generic ``type`` + ``config`` JSON row.
M1 registers datasources as first-class columns so connection details can be
validated, filtered and probed:

* add ``code`` (unique per tenant), ``dialect`` (pg|doris), ``host``, ``port``,
  ``database_name``, ``schema_name``, ``username``, ``readonly_probe_json``,
  ``last_tested_at`` and ``description``;
* backfill from the legacy ``type``/``config`` JSON for any existing row;
* replace the ``(tenant_id, name)`` uniqueness with ``(tenant_id, code)``,
  tighten ``status`` to ``unknown|ok|failed`` and drop ``type``/``config``;
* add ``verification_status`` (``unverified|verified``, default ``unverified``)
  and make ``secret_ref`` NOT NULL.  Verification only changes after a real
  Doris/PG instance is probed; no mock path can mark a datasource verified.

Downgrade restores ``type``/``config`` from the new columns (status becomes
``active``) so revision 0002's schema is usable again.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("cp_datasource", sa.Column("code", sa.String(length=64), nullable=True))
    op.add_column("cp_datasource", sa.Column("dialect", sa.String(length=16), nullable=True))
    op.add_column("cp_datasource", sa.Column("host", sa.String(length=255), nullable=True))
    op.add_column("cp_datasource", sa.Column("port", sa.Integer(), nullable=True))
    op.add_column("cp_datasource", sa.Column("database_name", sa.String(length=128), nullable=True))
    op.add_column("cp_datasource", sa.Column("schema_name", sa.String(length=128), nullable=True))
    op.add_column("cp_datasource", sa.Column("username", sa.String(length=128), nullable=True))
    op.add_column(
        "cp_datasource",
        sa.Column("readonly_probe_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "cp_datasource", sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("cp_datasource", sa.Column("description", sa.Text(), nullable=True))
    op.add_column(
        "cp_datasource",
        sa.Column(
            "verification_status",
            sa.String(length=16),
            server_default="unverified",
            nullable=False,
        ),
    )

    # Backfill existing rows from the 0002 type/config representation.
    op.execute(
        """
        UPDATE cp_datasource SET
            code = name,
            dialect = CASE
                WHEN type IN ('pg', 'doris') THEN type
                ELSE 'pg'
            END,
            host = COALESCE(NULLIF(config ->> 'host', ''), ''),
            port = COALESCE(
                NULLIF(config ->> 'port', '')::int,
                CASE WHEN type = 'doris' THEN 9030 ELSE 5432 END
            ),
            database_name = COALESCE(
                NULLIF(config ->> 'database', ''),
                NULLIF(config ->> 'database_name', ''),
                ''
            ),
            schema_name = NULLIF(config ->> 'schema', ''),
            username = COALESCE(
                NULLIF(config ->> 'username', ''),
                NULLIF(config ->> 'user', ''),
                ''
            ),
            description = NULLIF(config ->> 'description', ''),
            status = 'unknown'
        """
    )

    for column in ("code", "dialect", "host", "port", "database_name", "username"):
        op.alter_column("cp_datasource", column, nullable=False)

    op.drop_constraint(op.f("uq_cp_datasource_tenant_id_name"), "cp_datasource", type_="unique")
    op.create_unique_constraint(
        op.f("uq_cp_datasource_tenant_id_code"), "cp_datasource", ["tenant_id", "code"]
    )
    op.create_check_constraint(
        op.f("ck_cp_datasource_dialect"), "cp_datasource", "dialect IN ('pg', 'doris')"
    )
    op.create_check_constraint(
        op.f("ck_cp_datasource_status"),
        "cp_datasource",
        "status IN ('unknown', 'ok', 'failed')",
    )
    op.alter_column(
        "cp_datasource", "status", server_default=sa.text("'unknown'"), existing_type=sa.String(32)
    )
    op.create_check_constraint(
        op.f("ck_cp_datasource_verification_status"),
        "cp_datasource",
        "verification_status IN ('unverified', 'verified')",
    )
    # No placeholder values: every datasource must carry a secret reference.
    # Residual rows without one fail the upgrade instead of being scrubbed.
    op.alter_column("cp_datasource", "secret_ref", nullable=False)
    op.drop_column("cp_datasource", "type")
    op.drop_column("cp_datasource", "config")


def downgrade() -> None:
    op.add_column("cp_datasource", sa.Column("type", sa.String(length=32), nullable=True))
    op.add_column(
        "cp_datasource",
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=True,
        ),
    )
    # Drop the 0006 CHECK constraints before status becomes the legacy 'active'.
    op.drop_constraint(op.f("ck_cp_datasource_status"), "cp_datasource", type_="check")
    op.drop_constraint(
        op.f("ck_cp_datasource_verification_status"), "cp_datasource", type_="check"
    )
    op.drop_constraint(op.f("ck_cp_datasource_dialect"), "cp_datasource", type_="check")

    op.execute(
        """
        UPDATE cp_datasource SET
            type = dialect,
            config = jsonb_strip_nulls(
                jsonb_build_object(
                    'host', host,
                    'port', port,
                    'database', database_name,
                    'schema', schema_name,
                    'username', username
                )
            ),
            status = 'active'
        """
    )
    op.alter_column("cp_datasource", "secret_ref", nullable=True)
    for column in ("type", "config"):
        op.alter_column("cp_datasource", column, nullable=False)
    op.alter_column(
        "cp_datasource",
        "config",
        server_default=sa.text("'{}'::jsonb"),
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
    )

    op.drop_constraint(op.f("uq_cp_datasource_tenant_id_code"), "cp_datasource", type_="unique")
    op.create_unique_constraint(
        op.f("uq_cp_datasource_tenant_id_name"), "cp_datasource", ["tenant_id", "name"]
    )
    op.alter_column(
        "cp_datasource", "status", server_default=sa.text("'active'"), existing_type=sa.String(32)
    )

    for column in (
        "verification_status",
        "description",
        "last_tested_at",
        "readonly_probe_json",
        "username",
        "schema_name",
        "database_name",
        "port",
        "host",
        "dialect",
        "code",
    ):
        op.drop_column("cp_datasource", column)
