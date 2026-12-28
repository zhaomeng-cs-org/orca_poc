"""Revision 8 — releases, activations, quotas, audit status and agent versions.

* ``cp_release`` becomes the immutable M1 snapshot: legacy ``content``/
  ``checksum``/``released_at``/``created_by`` are renamed to ``snapshot``/
  ``snapshot_hash``/``published_at``/``published_by``; per-tenant integer
  ``version`` plus semantic/agent/prompt versions are added.
* new ``cp_release_activation`` with one current activation per target.
* ``cp_quota_policy`` moves from name/scope to subject policies
  (``subject_type``/``subject_key``/``period``) with rows/runtime/LLM caps.
* ``dp_audit_query_log`` gains the query ``status`` filter column.
* ``cp_agent_config`` gains monotonically allocated versions per name.

Existing M0 rows are preserved where a value can be mapped; the schema has
not been deployed, so destructive legacy columns are dropped.

Quota subjects are identified by ``subject_type`` (``tenant``/``user``/
``role``) plus ``subject_key`` (text). A separate nullable ``scope_id`` uuid
keeps the tenant/user entity id without overloading one column with two
identifier systems; role subjects keep ``scope_id`` NULL. The legacy uuid-only
schema cannot represent role rows, so downgrade refuses to run while role
policies exist instead of silently deleting them.

Downgrade rebuilds the legacy ``(tenant_id, name)`` agent uniqueness by
deleting all but the newest version per ``(tenant_id, name)`` before the
``version`` column is dropped, so repeated versions never collide with the
restored constraint. The surviving version number is stashed in the legacy
``config`` JSON and restored on the next upgrade.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # -- release ------------------------------------------------------------
    op.alter_column(
        "cp_release", "content", new_column_name="snapshot", existing_type=postgresql.JSONB()
    )
    op.alter_column(
        "cp_release",
        "checksum",
        new_column_name="snapshot_hash",
        existing_type=sa.String(length=64),
    )
    op.alter_column(
        "cp_release",
        "released_at",
        new_column_name="published_at",
        existing_type=sa.DateTime(timezone=True),
    )
    op.alter_column(
        "cp_release", "created_by", new_column_name="published_by", existing_type=sa.Uuid()
    )
    op.execute(
        "ALTER TABLE cp_release RENAME CONSTRAINT "
        "fk_cp_release_created_by_cp_user TO fk_cp_release_published_by_cp_user"
    )
    # Legacy free-form versions cannot be ordered; M0 was never deployed, so
    # map any stray non-numeric value to 1 before narrowing the type.
    op.execute("UPDATE cp_release SET version = '1' WHERE version !~ '^[0-9]+$'")
    op.alter_column(
        "cp_release",
        "version",
        existing_type=sa.String(length=64),
        type_=sa.Integer(),
        postgresql_using="version::integer",
        existing_nullable=False,
    )
    op.add_column(
        "cp_release",
        sa.Column("semantic_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "cp_release",
        sa.Column("agent_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "cp_release",
        sa.Column("prompt_version", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.execute("UPDATE cp_release SET snapshot_hash = repeat('0', 64) WHERE snapshot_hash IS NULL")
    op.alter_column(
        "cp_release",
        "snapshot_hash",
        existing_type=sa.String(length=64),
        nullable=False,
    )
    op.create_unique_constraint(
        op.f("uq_cp_release_tenant_id_version"), "cp_release", ["tenant_id", "version"]
    )
    op.execute(
        "UPDATE cp_release SET status = 'draft' "
        "WHERE status NOT IN ('draft', 'published', 'archived')"
    )
    op.create_check_constraint(
        op.f("ck_cp_release_status"),
        "cp_release",
        "status IN ('draft', 'published', 'archived')",
    )

    # -- release activation -------------------------------------------------
    op.create_table(
        "cp_release_activation",
        sa.Column("release_id", sa.Uuid(), nullable=False),
        sa.Column("target_type", sa.String(length=16), nullable=False),
        sa.Column("target_key", sa.String(length=128), nullable=False),
        sa.Column("is_current", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "activated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("activated_by", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column("superseded_by", sa.Uuid(), nullable=True),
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
            ["release_id"],
            ["cp_release.release_id"],
            name=op.f("fk_cp_release_activation_release_id_cp_release"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["activated_by"],
            ["cp_user.id"],
            name=op.f("fk_cp_release_activation_activated_by_cp_user"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["superseded_by"],
            ["cp_release_activation.id"],
            name=op.f("fk_cp_release_activation_superseded_by_cp_release_activation"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["cp_tenant.id"],
            name=op.f("fk_cp_release_activation_tenant_id_cp_tenant"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cp_release_activation")),
        sa.CheckConstraint(
            "target_type IN ('tenant', 'group', 'user')",
            name=op.f("ck_cp_release_activation_target_type"),
        ),
    )
    op.create_index(
        op.f("ix_cp_release_activation_release_id"),
        "cp_release_activation",
        ["release_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_cp_release_activation_tenant_id"),
        "cp_release_activation",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        "uq_cp_release_activation_current",
        "cp_release_activation",
        ["tenant_id", "target_type", "target_key"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )

    # -- quota policy -------------------------------------------------------
    op.drop_constraint(op.f("uq_cp_quota_policy_tenant_id_name"), "cp_quota_policy", type_="unique")
    op.alter_column(
        "cp_quota_policy",
        "scope_type",
        new_column_name="subject_type",
        existing_type=sa.String(length=32),
    )
    op.alter_column(
        "cp_quota_policy",
        "scope_id",
        new_column_name="subject_key",
        existing_type=sa.Uuid(),
        type_=sa.String(length=128),
        postgresql_using="COALESCE(scope_id::text, tenant_id::text)",
        nullable=False,
    )
    op.alter_column(
        "cp_quota_policy",
        "max_tokens",
        new_column_name="max_llm_tokens",
        existing_type=sa.BigInteger(),
    )
    op.alter_column(
        "cp_quota_policy",
        "enabled",
        new_column_name="is_active",
        existing_type=sa.Boolean(),
    )
    op.execute(
        "UPDATE cp_quota_policy SET subject_type = 'tenant' "
        "WHERE subject_type NOT IN ('tenant', 'user', 'role')"
    )
    op.alter_column(
        "cp_quota_policy",
        "subject_type",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
        server_default=None,
    )
    op.alter_column(
        "cp_quota_policy",
        "period",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
    )
    op.add_column("cp_quota_policy", sa.Column("max_rows", sa.Integer(), nullable=True))
    op.add_column("cp_quota_policy", sa.Column("max_runtime_ms", sa.Integer(), nullable=True))
    op.execute("UPDATE cp_quota_policy SET period = 'month' WHERE period NOT IN ('day', 'month')")
    op.drop_column("cp_quota_policy", "max_cost")
    op.drop_column("cp_quota_policy", "config")
    op.drop_column("cp_quota_policy", "name")
    op.create_unique_constraint(
        op.f("uq_cp_quota_policy_tenant_id_subject_type_subject_key_period"),
        "cp_quota_policy",
        ["tenant_id", "subject_type", "subject_key", "period"],
    )
    op.create_check_constraint(
        op.f("ck_cp_quota_policy_subject_type"),
        "cp_quota_policy",
        "subject_type IN ('tenant', 'user', 'role')",
    )
    op.create_check_constraint(
        op.f("ck_cp_quota_policy_period"), "cp_quota_policy", "period IN ('day', 'month')"
    )
    # Tenant/user subjects are real entities; keep their uuid in a dedicated
    # nullable column instead of parsing it back out of ``subject_key``. Role
    # subjects are string codes and deliberately leave this NULL.
    op.add_column("cp_quota_policy", sa.Column("scope_id", sa.Uuid(), nullable=True))
    op.execute(
        "UPDATE cp_quota_policy SET scope_id = subject_key::uuid "
        "WHERE subject_type IN ('tenant', 'user') AND subject_key ~ "
        "'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'"
    )
    op.create_check_constraint(
        op.f("ck_cp_quota_policy_scope_id"),
        "cp_quota_policy",
        "(subject_type = 'role' AND scope_id IS NULL) "
        "OR (subject_type IN ('tenant', 'user') AND scope_id IS NOT NULL)",
    )

    # -- audit --------------------------------------------------------------
    op.add_column(
        "dp_audit_query_log",
        sa.Column("status", sa.String(length=32), server_default="success", nullable=False),
    )
    op.create_index(
        "ix_dp_audit_query_log_tenant_occurred",
        "dp_audit_query_log",
        ["tenant_id", "occurred_at"],
        unique=False,
    )

    # -- agent configuration versions --------------------------------------
    op.add_column(
        "cp_agent_config",
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    # A 0008 downgrade stashes the surviving version in legacy ``config`` so the
    # round trip downgrade -> upgrade does not renumber it back to 1.
    op.execute(
        "UPDATE cp_agent_config SET version = (config ->> 'm1_version')::integer "
        "WHERE config ? 'm1_version' AND (config ->> 'm1_version') ~ '^[0-9]+$'"
    )
    op.execute("UPDATE cp_agent_config SET config = config - 'm1_version' WHERE config ? 'm1_version'")
    op.drop_constraint(op.f("uq_cp_agent_config_tenant_id_name"), "cp_agent_config", type_="unique")
    op.create_unique_constraint(
        op.f("uq_cp_agent_config_tenant_id_name_version"),
        "cp_agent_config",
        ["tenant_id", "name", "version"],
    )
    op.alter_column(
        "cp_agent_config",
        "status",
        existing_type=sa.String(length=32),
        server_default="draft",
        existing_nullable=False,
    )
    op.execute(
        "UPDATE cp_agent_config SET status = 'draft' "
        "WHERE status NOT IN ('draft', 'active', 'archived')"
    )
    op.execute(
        "UPDATE cp_prompt_template SET status = 'draft' "
        "WHERE status NOT IN ('draft', 'active', 'archived')"
    )
    op.create_check_constraint(
        op.f("ck_cp_agent_config_status"),
        "cp_agent_config",
        "status IN ('draft', 'active', 'archived')",
    )
    op.create_check_constraint(
        op.f("ck_cp_prompt_template_status"),
        "cp_prompt_template",
        "status IN ('draft', 'active', 'archived')",
    )


def downgrade() -> None:
    """Restore the 0007 shape.

    Retention boundary: the legacy quota schema identifies a subject with a
    single ``scope_id`` uuid, so role policies (string role codes) have no
    representable value there. To avoid silently dropping production data the
    downgrade **refuses to run** while any ``subject_type='role'`` row exists;
    an operator must export or delete those rows first. Tenant and user
    policies keep their ``scope_id`` uuid.

    Agent/prompt history beyond the newest version per ``(tenant_id, name)`` is
    dropped because the legacy schema has no ``version`` column and a plain
    unique constraint. The surviving row's version number is stashed in the
    legacy ``config`` JSON before the column is dropped and restored on a
    subsequent upgrade, so it is not renumbered back to 1.
    """
    bind = op.get_bind()
    role_count = int(
        bind.execute(
            sa.text("SELECT count(*) FROM cp_quota_policy WHERE subject_type = 'role'")
        ).scalar_one()
    )
    if role_count:
        raise RuntimeError(
            "Refusing to downgrade 0008: "
            f"{role_count} role quota policy row(s) exist in cp_quota_policy. "
            "The legacy 0007 schema stores quota subjects in a single uuid "
            "scope_id and cannot represent role codes. Export or delete these "
            "role policies, then re-run the downgrade."
        )
    op.drop_constraint(op.f("ck_cp_prompt_template_status"), "cp_prompt_template", type_="check")
    op.drop_constraint(op.f("ck_cp_agent_config_status"), "cp_agent_config", type_="check")
    op.alter_column(
        "cp_agent_config",
        "status",
        existing_type=sa.String(length=32),
        server_default="active",
        existing_nullable=False,
    )
    # Drop the version-aware uniqueness before mutating rows, collapse to the
    # newest version per (tenant_id, name), then rebuild the legacy constraint.
    op.drop_constraint(
        op.f("uq_cp_agent_config_tenant_id_name_version"), "cp_agent_config", type_="unique"
    )
    op.execute(
        "DELETE FROM cp_agent_config AS older USING cp_agent_config AS newer "
        "WHERE older.tenant_id = newer.tenant_id AND older.name = newer.name "
        "AND older.version < newer.version"
    )
    # Preserve the surviving version number across a later re-upgrade.
    op.execute(
        "UPDATE cp_agent_config SET config = config || "
        "jsonb_build_object('m1_version', version)"
    )
    op.drop_column("cp_agent_config", "version")
    op.create_unique_constraint(
        op.f("uq_cp_agent_config_tenant_id_name"), "cp_agent_config", ["tenant_id", "name"]
    )

    op.drop_index("ix_dp_audit_query_log_tenant_occurred", table_name="dp_audit_query_log")
    op.drop_column("dp_audit_query_log", "status")

    # -- quota --------------------------------------------------------------
    # Constraint-first: drop every M1 constraint that could reject the data
    # shape we are about to create, then mutate, then rebuild legacy objects.
    op.drop_constraint(op.f("ck_cp_quota_policy_period"), "cp_quota_policy", type_="check")
    op.drop_constraint(op.f("ck_cp_quota_policy_subject_type"), "cp_quota_policy", type_="check")
    op.drop_constraint(op.f("ck_cp_quota_policy_scope_id"), "cp_quota_policy", type_="check")
    op.drop_constraint(
        op.f("uq_cp_quota_policy_tenant_id_subject_type_subject_key_period"),
        "cp_quota_policy",
        type_="unique",
    )
    op.add_column("cp_quota_policy", sa.Column("name", sa.String(length=128), nullable=True))
    op.execute(
        "UPDATE cp_quota_policy SET name = subject_type || ':' || subject_key || ':' || period"
    )
    op.alter_column(
        "cp_quota_policy",
        "name",
        existing_type=sa.String(length=128),
        nullable=False,
    )
    op.add_column(
        "cp_quota_policy",
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "cp_quota_policy",
        sa.Column("max_cost", sa.Numeric(precision=18, scale=6), nullable=True),
    )
    # Role rows were rejected before any mutation; only tenant/user remain.
    op.drop_column("cp_quota_policy", "subject_key")
    op.drop_column("cp_quota_policy", "max_runtime_ms")
    op.drop_column("cp_quota_policy", "max_rows")
    op.alter_column(
        "cp_quota_policy",
        "period",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
    )
    op.alter_column(
        "cp_quota_policy",
        "subject_type",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
        server_default="tenant",
    )
    op.alter_column(
        "cp_quota_policy",
        "is_active",
        new_column_name="enabled",
        existing_type=sa.Boolean(),
    )
    op.alter_column(
        "cp_quota_policy",
        "max_llm_tokens",
        new_column_name="max_tokens",
        existing_type=sa.BigInteger(),
    )
    op.alter_column(
        "cp_quota_policy",
        "subject_type",
        new_column_name="scope_type",
        existing_type=sa.String(length=32),
    )
    op.create_unique_constraint(
        op.f("uq_cp_quota_policy_tenant_id_name"), "cp_quota_policy", ["tenant_id", "name"]
    )

    op.drop_index("uq_cp_release_activation_current", table_name="cp_release_activation")
    op.drop_index(op.f("ix_cp_release_activation_tenant_id"), table_name="cp_release_activation")
    op.drop_index(op.f("ix_cp_release_activation_release_id"), table_name="cp_release_activation")
    op.drop_table("cp_release_activation")

    op.drop_constraint(op.f("ck_cp_release_status"), "cp_release", type_="check")
    op.drop_constraint(op.f("uq_cp_release_tenant_id_version"), "cp_release", type_="unique")
    op.alter_column(
        "cp_release",
        "snapshot_hash",
        existing_type=sa.String(length=64),
        nullable=True,
    )
    op.drop_column("cp_release", "prompt_version")
    op.drop_column("cp_release", "agent_version")
    op.drop_column("cp_release", "semantic_version")
    op.alter_column(
        "cp_release",
        "version",
        existing_type=sa.Integer(),
        type_=sa.String(length=64),
        postgresql_using="version::text",
        existing_nullable=False,
    )
    op.execute(
        "ALTER TABLE cp_release RENAME CONSTRAINT "
        "fk_cp_release_published_by_cp_user TO fk_cp_release_created_by_cp_user"
    )
    op.alter_column(
        "cp_release", "published_by", new_column_name="created_by", existing_type=sa.Uuid()
    )
    op.alter_column(
        "cp_release",
        "published_at",
        new_column_name="released_at",
        existing_type=sa.DateTime(timezone=True),
    )
    op.alter_column(
        "cp_release",
        "snapshot_hash",
        new_column_name="checksum",
        existing_type=sa.String(length=64),
    )
    op.alter_column(
        "cp_release", "snapshot", new_column_name="content", existing_type=postgresql.JSONB()
    )
