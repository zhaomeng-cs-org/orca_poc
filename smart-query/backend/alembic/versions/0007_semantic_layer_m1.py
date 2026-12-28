"""Revision 7 — semantic layer, metrics and synonyms for M1.

Revision 0002 created generic semantic tables (``name``/``physical_*``/
``config``).  This revision keeps every existing row and reshapes that schema
to the M1 field draft:

* model: add ``dialect`` (backfilled from its datasource) and ``schema_name``;
* table: rename to ``model_id``/``table_name``/``business_name``/``comment``
  and add grain, primary keys, visibility and tenant-filter columns;
* column: rename to ``table_id``/``column_name``/``business_name`` and add
  semantic type, filterability, PII level/mask, enums and synonyms;
* metric: rename to ``model_id``/``expression_sql``, add time column, format
  JSON, synonyms, owner, calibre note and parent metric;
* new ``cp_metric_dimension``;
* synonym uniqueness moves to ``(target_type, target_id, term)``.

Legacy 0002 payload columns are migrated where M1 has an equivalent and then
dropped: model ``config.schema_name`` and an unambiguous table
``physical_schema`` move to ``cp_semantic_model.schema_name``;
metric ``unit``/``format`` move to ``format_config``; column
``is_dimension``/``is_measure`` feed ``semantic_type``. Legacy metric
``status`` values are mapped to the M1 enum before its CHECK is added
(``active``→``approved``, ``archived``→``deprecated``, anything else→``draft``).
No legacy column is kept alongside its replacement. Downgrade recreates the
dropped columns but cannot restore their values.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # -- semantic model -----------------------------------------------------
    op.add_column("cp_semantic_model", sa.Column("dialect", sa.String(length=16), nullable=True))
    op.add_column(
        "cp_semantic_model", sa.Column("schema_name", sa.String(length=128), nullable=True)
    )
    op.execute(
        """
        UPDATE cp_semantic_model AS m
        SET dialect = d.dialect,
            schema_name = NULLIF(m.config ->> 'schema_name', '')
        FROM cp_datasource AS d
        WHERE d.id = m.datasource_id
        """
    )
    op.execute("UPDATE cp_semantic_model SET dialect = 'pg' WHERE dialect IS NULL")
    op.alter_column("cp_semantic_model", "dialect", nullable=False)
    op.create_check_constraint(
        op.f("ck_cp_semantic_model_dialect"),
        "cp_semantic_model",
        "dialect IN ('pg', 'doris')",
    )
    op.create_check_constraint(
        op.f("ck_cp_semantic_model_status"),
        "cp_semantic_model",
        "status IN ('draft', 'active', 'archived')",
    )

    # -- semantic table -----------------------------------------------------
    op.alter_column(
        "cp_semantic_table",
        "semantic_model_id",
        new_column_name="model_id",
        existing_type=sa.Uuid(),
    )
    op.alter_column(
        "cp_semantic_table", "name", new_column_name="business_name", existing_type=sa.String(128)
    )
    op.alter_column(
        "cp_semantic_table",
        "physical_table",
        new_column_name="table_name",
        existing_type=sa.String(128),
    )
    op.alter_column(
        "cp_semantic_table", "description", new_column_name="comment", existing_type=sa.Text()
    )
    op.add_column("cp_semantic_table", sa.Column("grain", sa.String(length=255), nullable=True))
    op.add_column(
        "cp_semantic_table",
        sa.Column(
            "pk_columns",
            postgresql.ARRAY(sa.String(length=128)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
    )
    op.add_column(
        "cp_semantic_table",
        sa.Column("is_visible", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "cp_semantic_table",
        sa.Column("tenant_filter_column", sa.String(length=128), nullable=True),
    )
    op.drop_constraint(
        op.f("uq_cp_semantic_table_semantic_model_id_name"), "cp_semantic_table", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_cp_semantic_table_model_id_table_name"),
        "cp_semantic_table",
        ["model_id", "table_name"],
    )
    op.execute(
        "ALTER INDEX ix_cp_semantic_table_semantic_model_id RENAME TO ix_cp_semantic_table_model_id"
    )
    op.execute(
        "ALTER TABLE cp_semantic_table RENAME CONSTRAINT "
        "fk_cp_semantic_table_semantic_model_id_cp_semantic_model TO "
        "fk_cp_semantic_table_model_id_cp_semantic_model"
    )

    # -- semantic column ----------------------------------------------------
    op.alter_column(
        "cp_semantic_column",
        "semantic_table_id",
        new_column_name="table_id",
        existing_type=sa.Uuid(),
    )
    op.alter_column(
        "cp_semantic_column",
        "physical_column",
        new_column_name="column_name",
        existing_type=sa.String(128),
    )
    op.alter_column(
        "cp_semantic_column", "name", new_column_name="business_name", existing_type=sa.String(128)
    )
    op.add_column(
        "cp_semantic_column", sa.Column("semantic_type", sa.String(length=16), nullable=True)
    )
    op.add_column(
        "cp_semantic_column",
        sa.Column("is_filterable", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column(
        "cp_semantic_column",
        sa.Column("pii_level", sa.String(length=2), server_default="L0", nullable=False),
    )
    op.add_column(
        "cp_semantic_column", sa.Column("mask_rule", sa.String(length=255), nullable=True)
    )
    op.add_column(
        "cp_semantic_column",
        sa.Column(
            "enum_values",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "cp_semantic_column",
        sa.Column(
            "synonyms",
            postgresql.ARRAY(sa.String(length=128)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE cp_semantic_column SET semantic_type = CASE
            WHEN is_measure THEN 'measure'
            WHEN is_dimension THEN 'dimension'
            ELSE 'text'
        END
        """
    )
    op.alter_column("cp_semantic_column", "semantic_type", nullable=False, server_default="text")
    op.create_check_constraint(
        op.f("ck_cp_semantic_column_semantic_type"),
        "cp_semantic_column",
        "semantic_type IN ('dimension', 'time', 'measure', 'id', 'text')",
    )
    op.create_check_constraint(
        op.f("ck_cp_semantic_column_pii_level"),
        "cp_semantic_column",
        "pii_level IN ('L0', 'L1', 'L2', 'L3')",
    )
    op.drop_constraint(
        op.f("uq_cp_semantic_column_semantic_table_id_name"), "cp_semantic_column", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_cp_semantic_column_table_id_column_name"),
        "cp_semantic_column",
        ["table_id", "column_name"],
    )
    op.execute(
        "ALTER INDEX ix_cp_semantic_column_semantic_table_id RENAME TO ix_cp_semantic_column_table_id"
    )
    op.execute(
        "ALTER TABLE cp_semantic_column RENAME CONSTRAINT "
        "fk_cp_semantic_column_semantic_table_id_cp_semantic_table TO "
        "fk_cp_semantic_column_table_id_cp_semantic_table"
    )

    # -- metric -------------------------------------------------------------
    op.alter_column(
        "cp_metric", "semantic_model_id", new_column_name="model_id", existing_type=sa.Uuid()
    )
    op.alter_column(
        "cp_metric", "expression", new_column_name="expression_sql", existing_type=sa.Text()
    )
    op.add_column("cp_metric", sa.Column("time_column", sa.String(length=255), nullable=True))
    op.add_column(
        "cp_metric",
        sa.Column(
            "format_config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "cp_metric",
        sa.Column(
            "synonyms",
            postgresql.ARRAY(sa.String(length=128)),
            server_default=sa.text("'{}'::varchar[]"),
            nullable=False,
        ),
    )
    op.add_column("cp_metric", sa.Column("owner_id", sa.Uuid(), nullable=True))
    op.add_column("cp_metric", sa.Column("calibre_note", sa.Text(), nullable=True))
    op.add_column("cp_metric", sa.Column("parent_metric_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_cp_metric_owner_id_cp_user"),
        "cp_metric",
        "cp_user",
        ["owner_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        op.f("fk_cp_metric_parent_metric_id_cp_metric"),
        "cp_metric",
        "cp_metric",
        ["parent_metric_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_cp_metric_owner_id"), "cp_metric", ["owner_id"], unique=False)
    op.create_index(
        op.f("ix_cp_metric_parent_metric_id"), "cp_metric", ["parent_metric_id"], unique=False
    )
    op.drop_constraint(op.f("uq_cp_metric_tenant_id_code"), "cp_metric", type_="unique")
    op.create_unique_constraint(
        op.f("uq_cp_metric_model_id_code"), "cp_metric", ["model_id", "code"]
    )
    # Normalise legacy 0002 statuses before adding the narrower CHECK:
    # active -> approved (the M1 approved state), archived -> deprecated,
    # anything else -> draft. Doing this first avoids a CheckViolation.
    op.execute(
        "UPDATE cp_metric SET status = CASE "
        "WHEN status = 'active' THEN 'approved' "
        "WHEN status = 'archived' THEN 'deprecated' "
        "WHEN status IN ('draft', 'approved', 'deprecated') THEN status "
        "ELSE 'draft' END"
    )
    op.create_check_constraint(
        op.f("ck_cp_metric_status"), "cp_metric", "status IN ('draft', 'approved', 'deprecated')"
    )
    op.execute("ALTER INDEX ix_cp_metric_semantic_model_id RENAME TO ix_cp_metric_model_id")
    # Draft requires model-scoped metrics to cascade with their model.
    op.drop_constraint(
        op.f("fk_cp_metric_semantic_model_id_cp_semantic_model"), "cp_metric", type_="foreignkey"
    )
    op.create_foreign_key(
        op.f("fk_cp_metric_model_id_cp_semantic_model"),
        "cp_metric",
        "cp_semantic_model",
        ["model_id"],
        ["id"],
        ondelete="CASCADE",
    )

    # -- metric dimension ---------------------------------------------------
    op.create_table(
        "cp_metric_dimension",
        sa.Column("metric_id", sa.Uuid(), nullable=False),
        sa.Column("column_id", sa.Uuid(), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["metric_id"],
            ["cp_metric.id"],
            name=op.f("fk_cp_metric_dimension_metric_id_cp_metric"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["column_id"],
            ["cp_semantic_column.id"],
            name=op.f("fk_cp_metric_dimension_column_id_cp_semantic_column"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["cp_tenant.id"],
            name=op.f("fk_cp_metric_dimension_tenant_id_cp_tenant"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cp_metric_dimension")),
        sa.UniqueConstraint(
            "metric_id", "column_id", name=op.f("uq_cp_metric_dimension_metric_id_column_id")
        ),
    )
    op.create_index(
        op.f("ix_cp_metric_dimension_metric_id"),
        "cp_metric_dimension",
        ["metric_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cp_metric_dimension_column_id"),
        "cp_metric_dimension",
        ["column_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cp_metric_dimension_tenant_id"),
        "cp_metric_dimension",
        ["tenant_id"],
        unique=False,
    )

    # -- synonym ------------------------------------------------------------
    op.create_check_constraint(
        op.f("ck_cp_synonym_target_type"),
        "cp_synonym",
        "target_type IN ('table', 'column', 'metric')",
    )
    op.create_index(op.f("ix_cp_synonym_target_id"), "cp_synonym", ["target_id"], unique=False)
    op.drop_constraint(
        op.f("uq_cp_synonym_tenant_id_term_target_type"), "cp_synonym", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_cp_synonym_target_type_target_id_term"),
        "cp_synonym",
        ["target_type", "target_id", "term"],
    )

    # -- legacy 0002 payload cleanup ---------------------------------------
    # A table's physical schema is only meaningful at model level; migrate it
    # when every table in the model agrees and the model has no schema yet.
    op.execute(
        """
        UPDATE cp_semantic_model AS m
        SET schema_name = picked.physical_schema
        FROM (
            SELECT model_id, MIN(physical_schema) AS physical_schema
            FROM cp_semantic_table
            WHERE physical_schema IS NOT NULL AND physical_schema <> ''
            GROUP BY model_id
            HAVING COUNT(DISTINCT physical_schema) = 1
        ) AS picked
        WHERE m.id = picked.model_id AND m.schema_name IS NULL
        """
    )
    op.execute(
        """
        UPDATE cp_metric
        SET format_config = jsonb_strip_nulls(
            jsonb_build_object('legacy_format', format, 'unit', unit)
        ) || format_config
        WHERE format IS NOT NULL OR unit IS NOT NULL
        """
    )
    op.drop_column("cp_semantic_model", "config")
    op.drop_column("cp_semantic_table", "physical_schema")
    op.drop_column("cp_semantic_table", "config")
    op.drop_column("cp_semantic_column", "is_dimension")
    op.drop_column("cp_semantic_column", "is_measure")
    op.drop_column("cp_semantic_column", "config")
    op.drop_column("cp_metric", "format")
    op.drop_column("cp_metric", "unit")
    op.drop_column("cp_metric", "config")


def downgrade() -> None:
    # -- synonym ------------------------------------------------------------
    op.drop_constraint(
        op.f("uq_cp_synonym_target_type_target_id_term"), "cp_synonym", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_cp_synonym_tenant_id_term_target_type"),
        "cp_synonym",
        ["tenant_id", "term", "target_type"],
    )
    op.drop_index(op.f("ix_cp_synonym_target_id"), table_name="cp_synonym")
    op.drop_constraint(op.f("ck_cp_synonym_target_type"), "cp_synonym", type_="check")

    # -- metric dimension ---------------------------------------------------
    op.drop_index(op.f("ix_cp_metric_dimension_tenant_id"), table_name="cp_metric_dimension")
    op.drop_index(op.f("ix_cp_metric_dimension_column_id"), table_name="cp_metric_dimension")
    op.drop_index(op.f("ix_cp_metric_dimension_metric_id"), table_name="cp_metric_dimension")
    op.drop_table("cp_metric_dimension")

    # -- metric -------------------------------------------------------------
    op.drop_constraint(
        op.f("fk_cp_metric_model_id_cp_semantic_model"), "cp_metric", type_="foreignkey"
    )
    op.create_foreign_key(
        op.f("fk_cp_metric_semantic_model_id_cp_semantic_model"),
        "cp_metric",
        "cp_semantic_model",
        ["model_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.drop_constraint(op.f("ck_cp_metric_status"), "cp_metric", type_="check")
    op.drop_constraint(op.f("uq_cp_metric_model_id_code"), "cp_metric", type_="unique")
    op.create_unique_constraint(
        op.f("uq_cp_metric_tenant_id_code"), "cp_metric", ["tenant_id", "code"]
    )
    op.execute("ALTER INDEX ix_cp_metric_model_id RENAME TO ix_cp_metric_semantic_model_id")
    op.drop_index(op.f("ix_cp_metric_parent_metric_id"), table_name="cp_metric")
    op.drop_index(op.f("ix_cp_metric_owner_id"), table_name="cp_metric")
    op.drop_constraint(
        op.f("fk_cp_metric_parent_metric_id_cp_metric"), "cp_metric", type_="foreignkey"
    )
    op.drop_constraint(op.f("fk_cp_metric_owner_id_cp_user"), "cp_metric", type_="foreignkey")
    op.drop_column("cp_metric", "parent_metric_id")
    op.drop_column("cp_metric", "calibre_note")
    op.drop_column("cp_metric", "owner_id")
    op.drop_column("cp_metric", "synonyms")
    op.drop_column("cp_metric", "format_config")
    op.drop_column("cp_metric", "time_column")
    op.alter_column(
        "cp_metric", "expression_sql", new_column_name="expression", existing_type=sa.Text()
    )
    op.alter_column(
        "cp_metric", "model_id", new_column_name="semantic_model_id", existing_type=sa.Uuid()
    )

    # -- semantic column ----------------------------------------------------
    op.execute(
        "ALTER TABLE cp_semantic_column RENAME CONSTRAINT "
        "fk_cp_semantic_column_table_id_cp_semantic_table TO "
        "fk_cp_semantic_column_semantic_table_id_cp_semantic_table"
    )
    op.execute(
        "ALTER INDEX ix_cp_semantic_column_table_id RENAME TO ix_cp_semantic_column_semantic_table_id"
    )
    op.drop_constraint(
        op.f("uq_cp_semantic_column_table_id_column_name"),
        "cp_semantic_column",
        type_="unique",
    )
    op.create_unique_constraint(
        op.f("uq_cp_semantic_column_semantic_table_id_name"),
        "cp_semantic_column",
        ["table_id", "business_name"],
    )
    op.drop_constraint(op.f("ck_cp_semantic_column_pii_level"), "cp_semantic_column", type_="check")
    op.drop_constraint(
        op.f("ck_cp_semantic_column_semantic_type"), "cp_semantic_column", type_="check"
    )
    op.drop_column("cp_semantic_column", "synonyms")
    op.drop_column("cp_semantic_column", "enum_values")
    op.drop_column("cp_semantic_column", "mask_rule")
    op.drop_column("cp_semantic_column", "pii_level")
    op.drop_column("cp_semantic_column", "is_filterable")
    op.drop_column("cp_semantic_column", "semantic_type")
    op.alter_column(
        "cp_semantic_column", "business_name", new_column_name="name", existing_type=sa.String(128)
    )
    op.alter_column(
        "cp_semantic_column",
        "column_name",
        new_column_name="physical_column",
        existing_type=sa.String(128),
    )
    op.alter_column(
        "cp_semantic_column",
        "table_id",
        new_column_name="semantic_table_id",
        existing_type=sa.Uuid(),
    )

    # -- semantic table -----------------------------------------------------
    op.execute(
        "ALTER TABLE cp_semantic_table RENAME CONSTRAINT "
        "fk_cp_semantic_table_model_id_cp_semantic_model TO "
        "fk_cp_semantic_table_semantic_model_id_cp_semantic_model"
    )
    op.execute(
        "ALTER INDEX ix_cp_semantic_table_model_id RENAME TO ix_cp_semantic_table_semantic_model_id"
    )
    op.drop_constraint(
        op.f("uq_cp_semantic_table_model_id_table_name"), "cp_semantic_table", type_="unique"
    )
    op.create_unique_constraint(
        op.f("uq_cp_semantic_table_semantic_model_id_name"),
        "cp_semantic_table",
        ["model_id", "business_name"],
    )
    op.drop_column("cp_semantic_table", "tenant_filter_column")
    op.drop_column("cp_semantic_table", "is_visible")
    op.drop_column("cp_semantic_table", "pk_columns")
    op.drop_column("cp_semantic_table", "grain")
    op.alter_column(
        "cp_semantic_table", "comment", new_column_name="description", existing_type=sa.Text()
    )
    op.alter_column(
        "cp_semantic_table",
        "table_name",
        new_column_name="physical_table",
        existing_type=sa.String(128),
    )
    op.alter_column(
        "cp_semantic_table", "business_name", new_column_name="name", existing_type=sa.String(128)
    )
    op.alter_column(
        "cp_semantic_table",
        "model_id",
        new_column_name="semantic_model_id",
        existing_type=sa.Uuid(),
    )

    # -- semantic model -----------------------------------------------------
    op.drop_constraint(op.f("ck_cp_semantic_model_status"), "cp_semantic_model", type_="check")
    op.drop_constraint(op.f("ck_cp_semantic_model_dialect"), "cp_semantic_model", type_="check")
    op.drop_column("cp_semantic_model", "schema_name")
    op.drop_column("cp_semantic_model", "dialect")

    # -- restore legacy 0002 columns (structure only; values are not kept) ---
    op.add_column(
        "cp_semantic_model",
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "cp_semantic_table", sa.Column("physical_schema", sa.String(length=128), nullable=True)
    )
    op.add_column(
        "cp_semantic_table",
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "cp_semantic_column",
        sa.Column("is_dimension", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "cp_semantic_column",
        sa.Column("is_measure", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "cp_semantic_column",
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("cp_metric", sa.Column("format", sa.String(length=64), nullable=True))
    op.add_column("cp_metric", sa.Column("unit", sa.String(length=32), nullable=True))
    op.add_column(
        "cp_metric",
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
