"""Revision 3 — quotas, data-plane sessions/turns/SQL, feedback and audit."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TenantMixin, TimestampMixin, UUIDPrimaryKeyMixin


class QuotaPolicy(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "cp_quota_policy"
    __table_args__ = (
        UniqueConstraint("tenant_id", "subject_type", "subject_key", "period"),
        CheckConstraint(
            "subject_type IN ('tenant', 'user', 'role')", name="ck_cp_quota_policy_subject_type"
        ),
        CheckConstraint("period IN ('day', 'month')", name="ck_cp_quota_policy_period"),
        CheckConstraint(
            "(subject_type = 'role' AND scope_id IS NULL) "
            "OR (subject_type IN ('tenant', 'user') AND scope_id IS NOT NULL)",
            name="ck_cp_quota_policy_scope_id",
        ),
    )

    subject_type: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(128), nullable=False)
    # Tenant/user entity id kept apart from the text identifier so the two
    # identifier systems never share one column; NULL for role subjects.
    scope_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    period: Mapped[str] = mapped_column(String(16), nullable=False, server_default="month")
    max_queries: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_rows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_runtime_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_llm_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))


class QuerySession(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "dp_query_session"

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_user.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Snapshot binding: the data plane only ever reads the release by id.
    release_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("cp_release.release_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")
    client_info: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    turn_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class QueryTurn(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "dp_query_turn"
    __table_args__ = (
        UniqueConstraint("session_id", "turn_index"),
        Index("ix_dp_query_turn_tenant_id_created_at", "tenant_id", "created_at"),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("dp_query_session.id", ondelete="CASCADE"), nullable=False, index=True
    )
    turn_index: Mapped[int] = mapped_column(Integer, nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    clarification: Mapped[str | None] = mapped_column(Text, nullable=True)
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="pending")
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    trace: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class QuerySql(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """One audited SQL decision per turn (``turn_id`` is unique).

    ``status`` is ``ok`` / ``blocked`` / ``failed`` / ``clarify`` (an in-flight
    statement is inserted as ``running`` before execution and finalised in the
    turn's terminal transaction). ``unknown`` is only a defensive fallback when
    a terminal turn reaches persistence without a generator record.
    ``draft_sql`` is exactly what the model
    produced; ``rewritten_sql`` is the safety layer output that actually ran.
    A blocked statement keeps its draft for audit but is never executed.

    Retention: one row per turn, policy undecided — **M3 does not run a cleanup
    job** for this table. Do not add a scheduled deleter here.
    """

    __tablename__ = "dp_query_sql"
    __table_args__ = (
        UniqueConstraint("turn_id", name="uq_dp_query_sql_turn_id"),
        Index("ix_dp_query_sql_tenant_created", "tenant_id", "created_at"),
        {"comment": "One row per turn; retention policy undecided, no M3 cleanup job"},
    )

    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("dp_query_turn.id", ondelete="CASCADE"), nullable=False
    )
    datasource_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_datasource.id", ondelete="SET NULL"), nullable=True
    )
    release_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("cp_release.release_id", ondelete="SET NULL"),
        nullable=True,
    )
    #: Original statement produced by the model (never executed as-is).
    draft_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Safety-layer output; the statement that actually ran (NULL if blocked).
    rewritten_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    sql_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dialect: Mapped[str] = mapped_column(String(32), nullable=False, server_default="postgresql")
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="ok")
    row_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Principal snapshot captured when the turn ran; never re-derived later.
    perm_fp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    role_snapshot: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    #: Clarify rationale, block rule name, retry/attempt metadata.
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    explain: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class QueryFeedback(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "dp_query_feedback"

    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("dp_query_turn.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_user.id", ondelete="SET NULL"), nullable=True
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )


class AuditQueryLog(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """Append-only audit trail (never updated in place by application code)."""

    __tablename__ = "dp_audit_query_log"
    __table_args__ = (Index("ix_dp_audit_query_log_tenant_occurred", "tenant_id", "occurred_at"),)

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_user.id", ondelete="SET NULL"), nullable=True, index=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    turn_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="success")
    resource_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class QuotaUsage(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    __tablename__ = "dp_quota_usage"
    __table_args__ = (UniqueConstraint("tenant_id", "policy_id", "period_start"),)

    policy_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_quota_policy.id", ondelete="CASCADE"), nullable=False, index=True
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    queries_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    tokens_used: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    cost_used: Mapped[Decimal] = mapped_column(
        Numeric(18, 6), nullable=False, server_default=text("0")
    )


class ExportTask(UUIDPrimaryKeyMixin, TenantMixin, TimestampMixin, Base):
    """One CSV export of a turn's guarded SQL (progress + object location).

    ``status`` walks ``pending -> running -> succeeded|failed``. Rows are only
    written by the service/activities; the workflow itself never touches the DB.
    ``pages_done``/``bytes``/``object_key`` are the polling surface behind
    ``GET /query/exports/{task_id}``.
    """

    __tablename__ = "dp_export_task"
    __table_args__ = (
        Index("ix_dp_export_task_tenant_created", "tenant_id", "created_at"),
        Index("ix_dp_export_task_status_updated", "status", "updated_at"),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')",
            name="ck_dp_export_task_status",
        ),
        CheckConstraint("format IN ('csv')", name="ck_dp_export_task_format"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cp_user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("dp_query_session.id", ondelete="SET NULL"), nullable=True
    )
    turn_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("dp_query_turn.id", ondelete="SET NULL"), nullable=True, index=True
    )
    release_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cp_release.release_id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    format: Mapped[str] = mapped_column(String(8), nullable=False, server_default="csv")
    page_size: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1000"))
    #: Server-resolved statement copied from the turn's ``dp_query_sql`` row.
    #: No client-supplied SQL exists on this table.
    guarded_sql: Mapped[str] = mapped_column(Text, nullable=False)
    #: The turn's draft SQL; every activity re-guards *this* against the current
    #: snapshot so what runs is re-derived server-side, never replayed blindly.
    source_sql: Mapped[str] = mapped_column(Text, nullable=False)
    # Hash of the guarded/re-rendered SQL at task creation. A retry must not
    # silently export a different statement than the one that was approved.
    sql_ir_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    dialect: Mapped[str] = mapped_column(String(32), nullable=False, server_default="pg")
    pages_total: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pages_done: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    temporal_workflow_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    #: True when re-guarding ``source_sql`` against the *current* snapshot
    #: produced a different statement than the turn's audited ``rewritten_sql``.
    #: The export is never rejected for this: the current safety layer wins and
    #: every executed page records the SQL that actually ran.
    re_guarded: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    #: Structured before/after diff when ``re_guarded`` is true (NULL otherwise).
    policy_diff: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)


class ExportSql(UUIDPrimaryKeyMixin, TenantMixin, Base):
    """Append-only audit row for one executed export page.

    Written once per page execution (successful or failed); retries append a
    new row instead of updating the previous attempt, so the table is a log, not
    state. ``executed_sql`` is the exact statement handed to the adapter —
    including the pagination wrapper — not the turn's recorded SQL.

    ``page_no=0`` is the ``plan_pages`` COUNT(*) execution; real pages are 1+.

    ``export_id`` is RESTRICT (a task with audit rows cannot be deleted) while
    ``turn_id`` is SET NULL; when either reference is already gone at write time
    the column is written as NULL and the loss is noted in ``details``.

    Retention: **M3 does not run a cleanup job** for this table.
    """

    __tablename__ = "dp_export_sql"
    __table_args__ = (
        Index("ix_dp_export_sql_export_page", "export_id", "page_no"),
        Index("ix_dp_export_sql_tenant_executed", "tenant_id", "executed_at"),
        {
            "comment": (
                "Append-only export page audit; M3 has no cleanup job (retention policy undecided)"
            )
        },
    )

    export_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("dp_export_task.id", ondelete="RESTRICT"), nullable=True
    )
    turn_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("dp_query_turn.id", ondelete="SET NULL"), nullable=True
    )
    page_no: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Exact SQL passed to the adapter for this attempt (NULL if it failed
    #: before execution, e.g. the current guard rejected it).
    executed_sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    row_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    re_guarded: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    policy_diff: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Non-SQL annotations, e.g. ``stale_refs`` when a reference was nulled.
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
