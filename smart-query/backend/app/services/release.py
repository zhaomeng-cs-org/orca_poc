"""Release snapshot, publish gating, activation and rollback use-cases."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    AppError,
    ReleaseActivationConflictError,
    ReleaseGateError,
    ReleaseImmutableError,
    ReleaseNotActiveError,
    ReleaseNotFoundError,
    ReleaseStateError,
    SemanticNotFoundError,
)
from app.core.logging import get_logger
from app.models.query import QuotaPolicy  # noqa: F401  (keeps model metadata imported)
from app.models.rbac import Role, Tenant, User
from app.models.semantic import (
    AgentConfig,
    Datasource,
    Metric,
    MetricDimension,
    PromptTemplate,
    Release,
    ReleaseActivation,
    SemanticColumn,
    SemanticModel,
    SemanticTable,
    Synonym,
)
from app.outbox.service import enqueue_release_activated
from app.schemas.release import (
    ReleaseCreate,
    ReleasePublishRequest,
    ReleaseRollbackRequest,
    ReleaseUpdate,
)
from app.services import datasources as datasource_service
from app.services import semantic as semantic_service
from app.services.audit import record_audit

logger = get_logger(__name__)

__all__ = [
    "ReleasePage",
    "activate",
    "active_activation",
    "build_snapshot",
    "canonical_payload",
    "create_release",
    "delete_release",
    "get_release",
    "list_releases",
    "publish_release",
    "rollback_release",
    "snapshot_hash",
    "update_release",
]

_GATE_BY_SEMANTIC_CODE = {
    "expression_table_missing": "gate_1",
    "expression_table_invisible": "gate_1",
    "expression_column_missing": "gate_1",
    "expression_column_invisible": "gate_1",
    "time_column_missing": "gate_1",
    "time_column_invalid": "gate_1",
    "metric_dimension_missing": "gate_1",
    "pk_column_missing": "gate_1",
    "dialect_mismatch": "gate_1",
    "pii_mask_required": "gate_3",
    "metric_owner_required": "gate_4",
    "metric_calibre_required": "gate_4",
}

# Stable gate identifiers and human-readable names, in publish order.
GATE_DEFINITIONS: tuple[tuple[str, str], ...] = (
    ("gate_1", "semantic_integrity"),
    ("gate_2", "datasource_readonly_probe"),
    ("gate_3", "pii_masking"),
    ("gate_4", "metric_governance"),
    ("gate_5", "activation_target"),
)


def _gate_summary(
    errors: list[dict[str, str]], warnings: list[dict[str, str]]
) -> list[dict[str, object]]:
    """Per-gate pass/fail so callers can tell "checked and passed" from "skipped"."""
    return [
        {
            "gate": gate,
            "name": name,
            "status": "fail" if any(item["rule"] == gate for item in errors) else "pass",
            "error_count": sum(1 for item in errors if item["rule"] == gate),
            "warning_count": sum(1 for item in warnings if item["rule"] == gate),
        }
        for gate, name in GATE_DEFINITIONS
    ]


@dataclass(frozen=True, slots=True)
class ReleasePage:
    items: list[Release]
    total: int
    limit: int
    offset: int


def canonical_payload(snapshot: dict[str, Any]) -> str:
    """Canonical JSON: sorted keys, no insignificant whitespace."""
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def snapshot_hash(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_payload(snapshot).encode("utf-8")).hexdigest()


def _not_found() -> ReleaseNotFoundError:
    return ReleaseNotFoundError("Release not found", details={"reason": "release_not_found"})


def _state(reason: str) -> ReleaseStateError:
    return ReleaseStateError(details={"reason": reason})


def _gate_issue(resource_type: str, identifier: str, rule: str, message: str) -> dict[str, str]:
    return {
        "resource_type": resource_type,
        "identifier": identifier,
        "rule": rule,
        "message": message,
    }


async def get_release(
    session: AsyncSession, tenant_id: uuid.UUID, release_id: uuid.UUID
) -> Release:
    release = await session.scalar(
        select(Release).where(Release.tenant_id == tenant_id, Release.id == release_id)
    )
    if release is None:
        raise _not_found()
    return release


async def list_releases(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    status: str | None = None,
) -> ReleasePage:
    conditions = [Release.tenant_id == tenant_id]
    if status is not None:
        conditions.append(Release.status == status)
    total = await session.scalar(select(func.count()).select_from(Release).where(*conditions))
    rows = await session.scalars(
        select(Release)
        .where(*conditions)
        .order_by(Release.version.desc())
        .limit(limit)
        .offset(offset)
    )
    return ReleasePage(list(rows.all()), int(total or 0), limit, offset)


# --------------------------------------------------------------------------
# snapshot
# --------------------------------------------------------------------------
async def _load_models(
    session: AsyncSession, tenant_id: uuid.UUID, model_ids: list[uuid.UUID] | None
) -> list[SemanticModel]:
    conditions = [SemanticModel.tenant_id == tenant_id]
    if model_ids is not None:
        unique_ids = sorted(set(model_ids), key=str)
        if unique_ids:
            conditions.append(SemanticModel.id.in_(unique_ids))
        else:
            return []
    rows = await session.scalars(
        select(SemanticModel).where(*conditions).order_by(SemanticModel.name)
    )
    models = list(rows.all())
    if model_ids is not None and len(models) != len(set(model_ids)):
        raise SemanticNotFoundError(
            "Semantic model not found", details={"reason": "semantic_model_not_found"}
        )
    return models


async def _active_version(
    session: AsyncSession, model: type[AgentConfig] | type[PromptTemplate], tenant_id: uuid.UUID
) -> int:
    value = await session.scalar(
        select(func.max(model.version)).where(
            model.tenant_id == tenant_id, model.status == "active"
        )
    )
    return int(value or 0)


async def build_snapshot(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    model_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """Build the fixed tenant-wide snapshot shape used by every release."""
    models = await _load_models(session, tenant_id, model_ids)
    included_model_ids = [model.id for model in models]
    datasource_ids = sorted({model.datasource_id for model in models}, key=str)

    tables: list[SemanticTable] = []
    columns: list[SemanticColumn] = []
    metrics: list[Metric] = []
    dimensions: list[MetricDimension] = []
    if included_model_ids:
        tables = list(
            (
                await session.scalars(
                    select(SemanticTable)
                    .where(SemanticTable.model_id.in_(included_model_ids))
                    .order_by(SemanticTable.table_name)
                )
            ).all()
        )
    if tables:
        columns = list(
            (
                await session.scalars(
                    select(SemanticColumn)
                    .where(SemanticColumn.table_id.in_([table.id for table in tables]))
                    .order_by(SemanticColumn.column_name)
                )
            ).all()
        )
    if included_model_ids:
        metrics = list(
            (
                await session.scalars(
                    select(Metric)
                    .where(Metric.model_id.in_(included_model_ids))
                    .order_by(Metric.code)
                )
            ).all()
        )
    if metrics:
        dimensions = list(
            (
                await session.scalars(
                    select(MetricDimension).where(
                        MetricDimension.metric_id.in_([metric.id for metric in metrics])
                    )
                )
            ).all()
        )

    datasources = (
        list(
            (
                await session.scalars(
                    select(Datasource)
                    .where(Datasource.id.in_(datasource_ids))
                    .order_by(Datasource.code)
                )
            ).all()
        )
        if datasource_ids
        else []
    )

    table_ids = {table.id for table in tables}
    column_ids = {column.id for column in columns}
    metric_ids = {metric.id for metric in metrics}
    synonym_rows = list(
        (
            await session.scalars(
                select(Synonym).where(Synonym.tenant_id == tenant_id).order_by(Synonym.term)
            )
        ).all()
    )
    synonyms = [
        row
        for row in synonym_rows
        if (row.target_type == "table" and row.target_id in table_ids)
        or (row.target_type == "column" and row.target_id in column_ids)
        or (row.target_type == "metric" and row.target_id in metric_ids)
    ]

    # Published prompts are part of the immutable release: generators never
    # read cp_prompt_template at turn time and never inline prompt text.
    prompt_rows = list(
        (
            await session.scalars(
                select(PromptTemplate)
                .where(PromptTemplate.tenant_id == tenant_id, PromptTemplate.status == "active")
                .order_by(PromptTemplate.code, PromptTemplate.version.desc())
            )
        ).all()
    )
    prompt_by_code: dict[str, dict[str, Any]] = {}
    for row in prompt_rows:
        prompt_by_code.setdefault(
            row.code,
            {
                "id": str(row.id),
                "code": row.code,
                "name": row.name,
                "template_type": row.template_type,
                "content": row.content,
                "variables": list(row.variables or []),
                "version": row.version,
            },
        )

    table_by_id = {table.id: table for table in tables}
    model_by_id = {model.id: model for model in models}
    dimensions_by_metric: dict[uuid.UUID, list[MetricDimension]] = {}
    for dimension in dimensions:
        dimensions_by_metric.setdefault(dimension.metric_id, []).append(dimension)

    snapshot: dict[str, Any] = {
        "prompts": prompt_by_code,
        "datasources": [
            {
                "id": str(item.id),
                "code": item.code,
                "name": item.name,
                "dialect": item.dialect,
                "host": item.host,
                "port": item.port,
                "database_name": item.database_name,
                "schema_name": item.schema_name,
                "verification_status": item.verification_status,
            }
            for item in datasources
        ],
        "tables": [
            {
                "id": str(item.id),
                "model_id": str(item.model_id),
                "datasource_id": (
                    str(model_by_id[item.model_id].datasource_id)
                    if item.model_id in model_by_id
                    else None
                ),
                "table_name": item.table_name,
                "business_name": item.business_name,
                "comment": item.comment,
                "grain": item.grain,
                "pk_columns": list(item.pk_columns or []),
                "is_visible": item.is_visible,
                "tenant_filter_column": item.tenant_filter_column,
            }
            for item in tables
        ],
        "columns": [
            {
                "id": str(item.id),
                "table_id": str(item.table_id),
                "column_name": item.column_name,
                "data_type": item.data_type,
                "business_name": item.business_name,
                "semantic_type": item.semantic_type,
                "is_filterable": item.is_filterable,
                "pii_level": item.pii_level,
                "mask_rule": item.mask_rule,
                "enum_values": list(item.enum_values or []),
                "synonyms": list(item.synonyms or []),
            }
            for item in columns
        ],
        "metrics": [
            {
                "id": str(item.id),
                "model_id": str(item.model_id),
                "code": item.code,
                "name": item.name,
                "expression_sql": item.expression_sql,
                "aggregation": item.aggregation,
                "time_column": item.time_column,
                "format_config": dict(item.format_config or {}),
                "synonyms": list(item.synonyms or []),
                "owner_id": str(item.owner_id) if item.owner_id else None,
                "calibre_note": item.calibre_note,
                "status": item.status,
                "version": item.version,
                "dimensions": [
                    {"column_id": str(dimension.column_id), "is_default": dimension.is_default}
                    for dimension in sorted(
                        dimensions_by_metric.get(item.id, []),
                        key=lambda value: str(value.column_id),
                    )
                ],
            }
            for item in metrics
        ],
        "synonyms": [
            {
                "id": str(item.id),
                "target_type": item.target_type,
                "target_id": str(item.target_id) if item.target_id else None,
                "term": item.term,
                "weight": item.weight,
            }
            for item in synonyms
        ],
        "access_policy": {
            "row_filters": [
                {
                    "table_id": str(table.id),
                    "table_name": table.table_name,
                    "column": table.tenant_filter_column,
                }
                for table in tables
                if table.tenant_filter_column
            ],
            "column_masks": [
                {
                    "column_id": str(column.id),
                    "table_id": str(column.table_id),
                    "table_name": table_by_id[column.table_id].table_name,
                    "column_name": column.column_name,
                    "pii_level": column.pii_level,
                    "mask_rule": column.mask_rule,
                }
                for column in columns
                if column.pii_level != "L0" or column.mask_rule
            ],
        },
    }
    return snapshot


def _semantic_version_of(models: list[SemanticModel]) -> int:
    return max((model.version for model in models), default=0)


# --------------------------------------------------------------------------
# CRUD (drafts only)
# --------------------------------------------------------------------------
async def create_release(
    session: AsyncSession, tenant_id: uuid.UUID, payload: ReleaseCreate
) -> Release:
    models = await _load_models(session, tenant_id, payload.model_ids)
    snapshot = await build_snapshot(session, tenant_id, payload.model_ids)
    # The advisory lock serialises max+1 across sessions; the unique constraint
    # remains the final guard.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:tenant, 0))"),
        {"tenant": str(tenant_id)},
    )
    current = await session.scalar(
        select(func.max(Release.version)).where(Release.tenant_id == tenant_id)
    )
    release = Release(
        tenant_id=tenant_id,
        version=int(current or 0) + 1,
        semantic_version=_semantic_version_of(models),
        agent_version=await _active_version(session, AgentConfig, tenant_id),
        prompt_version=await _active_version(session, PromptTemplate, tenant_id),
        snapshot=snapshot,
        snapshot_hash=snapshot_hash(snapshot),
        status="draft",
        description=payload.description,
    )
    session.add(release)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise _state("version_conflict") from None
    await session.refresh(release)
    logger.info(
        "release_draft_created",
        release_id=str(release.id),
        version=release.version,
        snapshot_hash=release.snapshot_hash,
    )
    return release


async def update_release(
    session: AsyncSession, release: Release, payload: ReleaseUpdate
) -> Release:
    if release.status != "draft":
        raise ReleaseImmutableError(
            "Published release is immutable", details={"reason": "release_immutable"}
        )
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(release, field, value)
    await session.commit()
    await session.refresh(release)
    return release


async def delete_release(session: AsyncSession, release: Release) -> None:
    if release.status != "draft":
        raise ReleaseImmutableError(
            "Published release is immutable", details={"reason": "release_immutable"}
        )
    await session.delete(release)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise _state("release_in_use") from None


# --------------------------------------------------------------------------
# publish gates
# --------------------------------------------------------------------------
def _resource_of(path: str) -> tuple[str, str]:
    resource_type, separator, identifier = path.partition(":")
    if not separator:
        return "model", path
    return resource_type, identifier


def _snapshot_model_ids(snapshot: dict[str, Any]) -> list[uuid.UUID]:
    raw_ids = {
        item.get("model_id")
        for item in [*snapshot.get("tables", []), *snapshot.get("metrics", [])]
        if item.get("model_id")
    }
    result: list[uuid.UUID] = []
    for raw in raw_ids:
        try:
            result.append(uuid.UUID(str(raw)))
        except ValueError:
            continue
    # Keep deterministic order for stable error lists.
    return sorted(result, key=str)


async def _gate_semantic(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    snapshot: dict[str, Any],
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
) -> None:
    for model_id in _snapshot_model_ids(snapshot):
        try:
            model_errors, model_warnings = await semantic_service.validate_model(
                session, tenant_id, model_id
            )
        except SemanticNotFoundError:
            errors.append(
                _gate_issue("model", str(model_id), "gate_1", "snapshot model no longer exists")
            )
            continue
        for issue in model_errors:
            resource_type, identifier = _resource_of(issue.path)
            rule = _GATE_BY_SEMANTIC_CODE.get(issue.code, "gate_1")
            errors.append(_gate_issue(resource_type, identifier, rule, issue.message))
        for issue in model_warnings:
            resource_type, identifier = _resource_of(issue.path)
            warnings.append(_gate_issue(resource_type, identifier, "gate_1", issue.message))


async def _gate_datasources(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    snapshot: dict[str, Any],
    settings: Settings,
    errors: list[dict[str, str]],
    warnings: list[dict[str, str]],
) -> None:
    datasource_ids: list[uuid.UUID] = []
    for item in snapshot.get("datasources", []):
        try:
            datasource_ids.append(uuid.UUID(str(item.get("id"))))
        except (TypeError, ValueError):
            continue
    if not datasource_ids:
        return
    rows = list(
        (
            await session.scalars(
                select(Datasource).where(
                    Datasource.tenant_id == tenant_id, Datasource.id.in_(datasource_ids)
                )
            )
        ).all()
    )
    for datasource in sorted(rows, key=lambda item: item.code):
        if datasource.dialect == "doris" and datasource.verification_status != "verified":
            warnings.append(
                _gate_issue(
                    "datasource",
                    datasource.code,
                    "gate_2",
                    "unverified Doris datasource accepted as mock probe result",
                )
            )
            continue
        try:
            await datasource_service.probe_datasource(datasource, settings)
        except AppError as exc:
            # Never echo connection/credential detail into the gate response.
            errors.append(
                _gate_issue(
                    "datasource",
                    datasource.code,
                    "gate_2",
                    f"read-only probe failed ({exc.code})",
                )
            )


async def _resolve_target(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    target_type: str,
    target_key: str | None,
) -> tuple[str, str] | str:
    """Return canonical ``(target_type, target_key)`` or a gate-5 reason."""
    if target_type == "tenant":
        tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
        allowed = {str(tenant_id), tenant.code if tenant else ""}
        if target_key is not None and target_key not in allowed:
            return "tenant target_key must be the current tenant"
        return "tenant", str(tenant_id)
    if target_type == "user":
        if not target_key:
            return "user target_key is required"
        try:
            user_id = uuid.UUID(target_key)
        except ValueError:
            return "user target_key must be a user id"
        user = await session.scalar(
            select(User).where(User.tenant_id == tenant_id, User.id == user_id)
        )
        if user is None:
            return "user target does not exist in this tenant"
        return "user", str(user.id)
    if target_type == "group":
        if not target_key:
            return "group target_key is required"
        role = await session.scalar(
            select(Role).where(Role.tenant_id == tenant_id, Role.code == target_key)
        )
        if role is None:
            return "group target does not exist in this tenant"
        return "group", role.code
    return "unsupported target_type"


async def _run_gates(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    release: Release,
    target_type: str,
    target_key: str | None,
    settings: Settings,
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, object]]]:
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    resolved = await _resolve_target(session, tenant_id, target_type, target_key)
    if isinstance(resolved, str):
        errors.append(
            _gate_issue("activation", f"{target_type}:{target_key or ''}", "gate_5", resolved)
        )
    await _gate_semantic(session, tenant_id, release.snapshot, errors, warnings)
    await _gate_datasources(session, tenant_id, release.snapshot, settings, errors, warnings)
    return errors, warnings, _gate_summary(errors, warnings)


# --------------------------------------------------------------------------
# activation / rollback
# --------------------------------------------------------------------------
async def _activation_conflict(
    session: AsyncSession, activation: ReleaseActivation
) -> ReleaseActivationConflictError:
    """Build the 409 body: which target/release collided and what to do next.

    ``current_release_id`` is re-read after the lost race rather than taken from
    the pre-race snapshot: on a target's first activation that snapshot has no
    current row, while the winner has already committed one by the time the
    unique violation surfaces. It stays None only if that lookup finds nothing.
    """
    current_release_id: uuid.UUID | None = await session.scalar(
        select(ReleaseActivation.release_id)
        .where(
            ReleaseActivation.tenant_id == activation.tenant_id,
            ReleaseActivation.target_type == activation.target_type,
            ReleaseActivation.target_key == activation.target_key,
            ReleaseActivation.is_current.is_(True),
        )
        .limit(1)
    )
    return ReleaseActivationConflictError(
        "Only one current activation is allowed per target",
        details={
            "reason": "activation_conflict",
            "conflict_on": {
                "target_type": activation.target_type,
                "target_key": activation.target_key,
                "release_id": str(activation.release_id),
                "current_release_id": (
                    str(current_release_id) if current_release_id is not None else None
                ),
            },
            "suggested_action": (
                "Re-read the current activation for this target, archive or "
                "supersede it if needed, then retry."
            ),
        },
    )


async def _flush_activation(session: AsyncSession, activation: ReleaseActivation) -> None:
    """Flush the activation INSERT/UPDATE, mapping the unique race to 409.

    The partial unique index is checked per statement, so a concurrent publish
    or rollback of the same target surfaces here rather than at commit. Leaving
    it uncaught would bubble up as a 500 IntegrityError.
    """
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        conflict = await _activation_conflict(session, activation)
        raise conflict from None


async def _commit_activation(
    session: AsyncSession, activation: ReleaseActivation
) -> ReleaseActivation:
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        conflict = await _activation_conflict(session, activation)
        raise conflict from None
    await session.refresh(activation)
    return activation


async def _stage_activation(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    release: Release,
    target_type: str,
    target_key: str,
    *,
    actor_id: uuid.UUID | None,
    reason: str | None,
) -> ReleaseActivation:
    """Stage an activation and its Tier A outbox row (no commit yet).

    The outbox insert shares the activation's transaction: if the commit fails,
    neither the activation nor its event survives.
    """
    old = await session.scalar(
        select(ReleaseActivation).where(
            ReleaseActivation.tenant_id == tenant_id,
            ReleaseActivation.target_type == target_type,
            ReleaseActivation.target_key == target_key,
            ReleaseActivation.is_current.is_(True),
        )
    )
    if old is not None:
        old.is_current = False
    activation = ReleaseActivation(
        tenant_id=tenant_id,
        release_id=release.release_id,
        target_type=target_type,
        target_key=target_key,
        is_current=True,
        activated_at=datetime.now(UTC),
        activated_by=actor_id,
        reason=reason,
    )
    session.add(activation)
    await _flush_activation(session, activation)
    if old is not None:
        old.superseded_by = activation.id
    await enqueue_release_activated(
        session,
        tenant_id=tenant_id,
        release=release,
        activation=activation,
    )
    # Audit is part of the same commit (never sent through MQ): activation,
    # outbox row and audit row either all persist or none do.
    record_audit(
        session,
        tenant_id=tenant_id,
        action="release.activated",
        user_id=actor_id,
        resource_type="release",
        resource_id=str(release.release_id),
        detail={
            "version": release.version,
            "target_type": target_type,
            "target_key": target_key,
            "reason": reason,
            "activation_id": str(activation.id),
        },
    )
    return activation


async def activate(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    release: Release,
    target_type: str,
    target_key: str,
    *,
    actor_id: uuid.UUID | None,
    reason: str | None,
) -> ReleaseActivation:
    activation = await _stage_activation(
        session,
        tenant_id,
        release,
        target_type,
        target_key,
        actor_id=actor_id,
        reason=reason,
    )
    return await _commit_activation(session, activation)


async def publish_release(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    release: Release,
    payload: ReleasePublishRequest,
    settings: Settings,
    *,
    actor_id: uuid.UUID | None,
) -> tuple[Release, ReleaseActivation, list[dict[str, str]], list[dict[str, object]]]:
    if release.status != "draft":
        raise ReleaseStateError(
            "Only draft releases can be published",
            details={"reason": "release_not_draft", "status": release.status},
        )
    resolved = await _resolve_target(session, tenant_id, payload.target_type, payload.target_key)
    canonical_key = payload.target_key or ""
    if isinstance(resolved, tuple):
        _, canonical_key = resolved
    errors, warnings, gates = await _run_gates(
        session,
        tenant_id,
        release,
        payload.target_type,
        payload.target_key,
        settings,
    )
    if errors:
        raise ReleaseGateError(
            "Release gate check failed",
            details={"errors": errors, "warnings": warnings, "gates": gates},
        )
    release.status = "published"
    release.published_at = datetime.now(UTC)
    release.published_by = actor_id
    activation = await activate(
        session,
        tenant_id,
        release,
        payload.target_type,
        canonical_key,
        actor_id=actor_id,
        reason=payload.reason or "publish",
    )
    await session.refresh(release)
    logger.info(
        "release_published",
        release_id=str(release.id),
        version=release.version,
        target_type=payload.target_type,
        target_key=canonical_key,
    )
    return release, activation, warnings, gates


async def active_activation(
    session: AsyncSession, tenant_id: uuid.UUID, target_type: str, target_key: str | None
) -> ReleaseActivation:
    resolved = await _resolve_target(session, tenant_id, target_type, target_key)
    if isinstance(resolved, str):
        raise ReleaseNotActiveError(
            "No active release for target", details={"reason": "invalid_target"}
        )
    _, canonical_key = resolved
    activation = await session.scalar(
        select(ReleaseActivation).where(
            ReleaseActivation.tenant_id == tenant_id,
            ReleaseActivation.target_type == target_type,
            ReleaseActivation.target_key == canonical_key,
            ReleaseActivation.is_current.is_(True),
        )
    )
    if activation is None:
        raise ReleaseNotActiveError(
            "No active release for target",
            details={"reason": "no_active_release", "target_type": target_type},
        )
    return activation


async def rollback_release(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    release: Release,
    payload: ReleaseRollbackRequest,
    *,
    actor_id: uuid.UUID | None,
) -> tuple[list[ReleaseActivation], list[dict[str, str]]]:
    """Activate the latest earlier published release per target.

    The rolled-back release row is never modified: rollback is an activation
    change only, and targets without an earlier published release are skipped
    without failing the whole call.
    """
    if release.status != "published":
        raise ReleaseStateError(
            "Only published releases can be rolled back",
            details={"reason": "release_not_published", "status": release.status},
        )
    activated: list[ReleaseActivation] = []
    skipped: list[dict[str, str]] = []
    for target in payload.targets:
        resolved = await _resolve_target(session, tenant_id, target.target_type, target.target_key)
        if isinstance(resolved, str):
            skipped.append(
                {
                    "target_type": target.target_type,
                    "target_key": target.target_key,
                    "reason": resolved,
                }
            )
            continue
        target_type, canonical_key = resolved
        current = await session.scalar(
            select(ReleaseActivation).where(
                ReleaseActivation.tenant_id == tenant_id,
                ReleaseActivation.target_type == target_type,
                ReleaseActivation.target_key == canonical_key,
                ReleaseActivation.is_current.is_(True),
            )
        )
        if current is None:
            skipped.append(
                {
                    "target_type": target_type,
                    "target_key": canonical_key,
                    "reason": "target_not_active",
                }
            )
            continue
        current_release = await session.scalar(
            select(Release).where(Release.release_id == current.release_id)
        )
        if current_release is None or current_release.version != release.version:
            skipped.append(
                {
                    "target_type": target_type,
                    "target_key": canonical_key,
                    "reason": "target_not_on_release",
                }
            )
            continue
        earlier = await session.scalar(
            select(Release)
            .join(
                ReleaseActivation,
                ReleaseActivation.release_id == Release.release_id,
            )
            .where(
                ReleaseActivation.tenant_id == tenant_id,
                ReleaseActivation.target_type == target_type,
                ReleaseActivation.target_key == canonical_key,
                ReleaseActivation.release_id != release.release_id,
                Release.status == "published",
                Release.version < release.version,
            )
            .order_by(Release.version.desc())
            .limit(1)
        )
        if earlier is None:
            skipped.append(
                {
                    "target_type": target_type,
                    "target_key": canonical_key,
                    "reason": "no_earlier_published_release",
                }
            )
            continue
        current.is_current = False
        activation = ReleaseActivation(
            tenant_id=tenant_id,
            release_id=earlier.release_id,
            target_type=target_type,
            target_key=canonical_key,
            is_current=True,
            activated_at=datetime.now(UTC),
            activated_by=actor_id,
            reason=payload.reason or f"rollback from {release.version}",
        )
        session.add(activation)
        await _flush_activation(session, activation)
        current.superseded_by = activation.id
        activated.append(await _commit_activation(session, activation))
    logger.info(
        "release_rollback",
        release_id=str(release.id),
        activated=len(activated),
        skipped=len(skipped),
    )
    return activated, skipped
