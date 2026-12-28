"""Revision 2 — semantic layer, metrics, prompt/eval assets and releases."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDPrimaryKeyMixin


class Datasource(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_datasource"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code"),
        CheckConstraint("dialect IN ('pg', 'doris')", name="ck_cp_datasource_dialect"),
        CheckConstraint("status IN ('unknown', 'ok', 'failed')", name="ck_cp_datasource_status"),
        CheckConstraint(
            "verification_status IN ('unverified', 'verified')",
            name="ck_cp_datasource_verification_status",
        ),
    )

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    dialect: Mapped[str] = mapped_column(String(16), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    database_name: Mapped[str] = mapped_column(String(128), nullable=False)
    schema_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    username: Mapped[str] = mapped_column(String(128), nullable=False)
    # Reference into a secret manager; raw credentials never live in this table.
    secret_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    readonly_probe_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="unknown")
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Only a real-instance verification may promote this; mock tests never do.
    verification_status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="unverified"
    )


class SemanticModel(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_semantic_model"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name"),
        CheckConstraint("dialect IN ('pg', 'doris')", name="ck_cp_semantic_model_dialect"),
        CheckConstraint(
            "status IN ('draft', 'active', 'archived')", name="ck_cp_semantic_model_status"
        ),
    )

    datasource_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_datasource.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    dialect: Mapped[str] = mapped_column(String(16), nullable=False)
    schema_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")
    # Legacy 0002 payload; kept so existing rows survive migration 0007.
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class SemanticTable(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_semantic_table"
    __table_args__ = (UniqueConstraint("model_id", "table_name"),)

    model_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("cp_semantic_model.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    table_name: Mapped[str] = mapped_column(String(128), nullable=False)
    business_name: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    grain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pk_columns: Mapped[list[str]] = mapped_column(
        ARRAY(String(128)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    is_visible: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    tenant_filter_column: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Legacy 0002 fields, retained for data compatibility.
    physical_schema: Mapped[str | None] = mapped_column(String(128), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class SemanticColumn(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_semantic_column"
    __table_args__ = (
        UniqueConstraint("table_id", "column_name"),
        CheckConstraint(
            "semantic_type IN ('dimension', 'time', 'measure', 'id', 'text')",
            name="ck_cp_semantic_column_semantic_type",
        ),
        CheckConstraint(
            "pii_level IN ('L0', 'L1', 'L2', 'L3')", name="ck_cp_semantic_column_pii_level"
        ),
    )

    table_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("cp_semantic_table.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    column_name: Mapped[str] = mapped_column(String(128), nullable=False)
    data_type: Mapped[str] = mapped_column(String(64), nullable=False)
    business_name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    semantic_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="text")
    is_filterable: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    pii_level: Mapped[str] = mapped_column(String(2), nullable=False, server_default="L0")
    mask_rule: Mapped[str | None] = mapped_column(String(255), nullable=True)
    enum_values: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    synonyms: Mapped[list[str]] = mapped_column(
        ARRAY(String(128)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    # Legacy 0002 flags, retained for data compatibility.
    is_dimension: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    is_measure: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class Metric(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_metric"
    __table_args__ = (
        UniqueConstraint("model_id", "code"),
        CheckConstraint(
            "status IN ('draft', 'approved', 'deprecated')", name="ck_cp_metric_status"
        ),
    )

    model_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_semantic_model.id", ondelete="CASCADE"), nullable=True, index=True
    )
    code: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    expression_sql: Mapped[str] = mapped_column(Text, nullable=False)
    aggregation: Mapped[str | None] = mapped_column(String(32), nullable=True)
    time_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    format_config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    synonyms: Mapped[list[str]] = mapped_column(
        ARRAY(String(128)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_user.id", ondelete="SET NULL"), nullable=True, index=True
    )
    calibre_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    parent_metric_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_metric.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Legacy 0002 fields, retained for data compatibility.
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    metric_type: Mapped[str] = mapped_column(String(32), nullable=False, server_default="atomic")
    format: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class MetricDimension(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_metric_dimension"
    __table_args__ = (UniqueConstraint("metric_id", "column_id"),)

    metric_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_metric.id", ondelete="CASCADE"), nullable=False, index=True
    )
    column_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_semantic_column.id", ondelete="CASCADE"), nullable=False, index=True
    )
    is_default: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))


class MetricLineage(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_metric_lineage"

    metric_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_metric.id", ondelete="CASCADE"), nullable=False, index=True
    )
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # Logical pointer (semantic table/column/metric); kept loose on purpose so
    # lineage survives object renames tracked elsewhere.
    source_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    relation: Mapped[str] = mapped_column(String(32), nullable=False, server_default="derived_from")


class Synonym(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_synonym"
    __table_args__ = (
        UniqueConstraint("target_type", "target_id", "term"),
        CheckConstraint(
            "target_type IN ('table', 'column', 'metric')", name="ck_cp_synonym_target_type"
        ),
    )

    term: Mapped[str] = mapped_column(String(128), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True, index=True)
    target_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    weight: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1.0"))


class AgentConfig(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_agent_config"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", "version"),
        CheckConstraint(
            "status IN ('draft', 'active', 'archived')", name="ck_cp_agent_config_status"
        ),
    )

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # LiteLLM-routed model id, e.g. "openai/gpt-4o-mini" is a LiteLLM string,
    # never a direct vendor SDK call. Vendor SDKs stay forbidden in app code.
    llm_model: Mapped[str] = mapped_column(String(128), nullable=False)
    temperature: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0.0"))
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    tools: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")


class PromptTemplate(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_prompt_template"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", "version"),
        CheckConstraint(
            "status IN ('draft', 'active', 'archived')", name="ck_cp_prompt_template_status"
        ),
    )

    code: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    template_type: Mapped[str] = mapped_column(String(32), nullable=False, server_default="system")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    variables: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")


class EvalSet(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_eval_set"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class EvalCase(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_eval_case"

    eval_set_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_eval_set.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class Release(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """Immutable semantic/agent snapshot.

    ``release_id`` is the public handle the data plane resolves. Rows become
    immutable once a draft is published: no endpoint may change ``version``,
    ``snapshot`` or ``snapshot_hash``. A republish creates a new row/version.
    """

    __tablename__ = "cp_release"
    __table_args__ = (
        UniqueConstraint("release_id"),
        UniqueConstraint("tenant_id", "version"),
        CheckConstraint(
            "status IN ('draft', 'published', 'archived')", name="ck_cp_release_status"
        ),
    )

    release_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, default=uuid.uuid4)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    semantic_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    agent_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    prompt_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="draft")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_user.id", ondelete="SET NULL"), nullable=True
    )


class ReleaseActivation(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """One row per activation; ``is_current`` is unique per target."""

    __tablename__ = "cp_release_activation"
    __table_args__ = (
        Index(
            "uq_cp_release_activation_current",
            "tenant_id",
            "target_type",
            "target_key",
            unique=True,
            postgresql_where=text("is_current"),
        ),
        CheckConstraint(
            "target_type IN ('tenant', 'group', 'user')",
            name="ck_cp_release_activation_target_type",
        ),
    )

    release_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_release.release_id", ondelete="RESTRICT"), nullable=False, index=True
    )
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_key: Mapped[str] = mapped_column(String(128), nullable=False)
    is_current: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    activated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    activated_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_user.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_release_activation.id", ondelete="SET NULL"), nullable=True
    )
