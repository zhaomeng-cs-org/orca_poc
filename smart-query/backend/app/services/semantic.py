"""Semantic layer use-cases: CRUD, validation, graph and shared lookups."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import (
    ErrorCode,
    SemanticConflictError,
    SemanticNotFoundError,
    SemanticValidationError,
)
from app.models.rbac import User
from app.models.semantic import (
    Datasource,
    Metric,
    MetricDimension,
    MetricLineage,
    SemanticColumn,
    SemanticModel,
    SemanticTable,
    Synonym,
)
from app.outbox.service import enqueue_semantic_changed
from app.schemas.semantic import (
    ColumnCreate,
    ColumnRead,
    ColumnUpdate,
    GraphMetric,
    GraphResponse,
    GraphTableRef,
    MetricCreate,
    MetricDimensionRead,
    MetricFormat,
    MetricRead,
    MetricUpdate,
    SemanticModelCreate,
    SemanticModelRead,
    SemanticModelUpdate,
    TableCreate,
    TableRead,
    TableUpdate,
    ValidationIssue,
)

_IDENTIFIER_REF = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\b")


@dataclass(frozen=True, slots=True)
class Page:
    items: list[Any]
    total: int
    limit: int
    offset: int


def _not_found(what: str) -> SemanticNotFoundError:
    return SemanticNotFoundError(f"{what} not found", details={"reason": f"{what}_not_found"})


def _conflict(reason: str) -> SemanticConflictError:
    return SemanticConflictError(details={"reason": reason})


async def _commit(session: AsyncSession, *, conflict_reason: str) -> None:
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise _conflict(conflict_reason) from None


async def _changed(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    model_id: uuid.UUID | None,
    action: str,
    resource: str,
    resource_id: uuid.UUID | None,
    details: dict[str, Any] | None = None,
) -> None:
    """Stage the Tier A ``cp.semantic.changed`` row in the current transaction."""
    await enqueue_semantic_changed(
        session,
        tenant_id=tenant_id,
        model_id=model_id,
        action=action,
        resource=resource,
        resource_id=resource_id,
        details=details,
    )


async def _model_id_of_table(session: AsyncSession, table_id: uuid.UUID) -> uuid.UUID | None:
    model_id: uuid.UUID | None = await session.scalar(
        select(SemanticTable.model_id).where(SemanticTable.id == table_id)
    )
    return model_id


# --------------------------------------------------------------------------
# lookups
# --------------------------------------------------------------------------
async def get_model(
    session: AsyncSession, tenant_id: uuid.UUID, model_id: uuid.UUID
) -> SemanticModel:
    model = await session.scalar(
        select(SemanticModel).where(
            SemanticModel.tenant_id == tenant_id, SemanticModel.id == model_id
        )
    )
    if model is None:
        raise _not_found("semantic_model")
    return model


async def get_table(
    session: AsyncSession, tenant_id: uuid.UUID, table_id: uuid.UUID
) -> SemanticTable:
    table = await session.scalar(
        select(SemanticTable).where(
            SemanticTable.tenant_id == tenant_id, SemanticTable.id == table_id
        )
    )
    if table is None:
        raise _not_found("semantic_table")
    return table


async def get_column(
    session: AsyncSession, tenant_id: uuid.UUID, column_id: uuid.UUID
) -> SemanticColumn:
    column = await session.scalar(
        select(SemanticColumn).where(
            SemanticColumn.tenant_id == tenant_id, SemanticColumn.id == column_id
        )
    )
    if column is None:
        raise _not_found("semantic_column")
    return column


async def get_metric(session: AsyncSession, tenant_id: uuid.UUID, metric_id: uuid.UUID) -> Metric:
    metric = await session.scalar(
        select(Metric).where(Metric.tenant_id == tenant_id, Metric.id == metric_id)
    )
    if metric is None:
        raise _not_found("metric")
    return metric


async def _ensure_datasource(
    session: AsyncSession, tenant_id: uuid.UUID, datasource_id: uuid.UUID
) -> Datasource:
    datasource = await session.scalar(
        select(Datasource).where(Datasource.tenant_id == tenant_id, Datasource.id == datasource_id)
    )
    if datasource is None:
        raise _not_found("datasource")
    return datasource


# --------------------------------------------------------------------------
# semantic models
# --------------------------------------------------------------------------
async def list_models(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    name: str | None = None,
) -> Page:
    conditions = [SemanticModel.tenant_id == tenant_id]
    if name:
        conditions.append(SemanticModel.name.ilike(f"%{name}%"))
    total = await session.scalar(select(func.count()).select_from(SemanticModel).where(*conditions))
    rows = await session.scalars(
        select(SemanticModel)
        .where(*conditions)
        .order_by(SemanticModel.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return Page(list(rows.all()), int(total or 0), limit, offset)


async def create_model(
    session: AsyncSession, tenant_id: uuid.UUID, payload: SemanticModelCreate
) -> SemanticModel:
    await _ensure_datasource(session, tenant_id, payload.datasource_id)
    model = SemanticModel(tenant_id=tenant_id, **payload.model_dump())
    session.add(model)
    await _changed(
        session,
        tenant_id=tenant_id,
        model_id=None,
        action="created",
        resource="semantic_model",
        resource_id=None,
    )
    await _commit(session, conflict_reason="duplicate_model_name")
    await session.refresh(model)
    return model


async def update_model(
    session: AsyncSession, model: SemanticModel, payload: SemanticModelUpdate
) -> SemanticModel:
    changes = payload.model_dump(exclude_unset=True)
    if "datasource_id" in changes:
        await _ensure_datasource(session, model.tenant_id, changes["datasource_id"])
    for field, value in changes.items():
        setattr(model, field, value)
    await _changed(
        session,
        tenant_id=model.tenant_id,
        model_id=model.id,
        action="updated",
        resource="semantic_model",
        resource_id=model.id,
        details={"fields": sorted(changes)},
    )
    await _commit(session, conflict_reason="duplicate_model_name")
    await session.refresh(model)
    return model


async def delete_model(session: AsyncSession, model: SemanticModel) -> None:
    await _changed(
        session,
        tenant_id=model.tenant_id,
        model_id=model.id,
        action="deleted",
        resource="semantic_model",
        resource_id=model.id,
    )
    await session.delete(model)
    await session.commit()


# --------------------------------------------------------------------------
# tables
# --------------------------------------------------------------------------
async def list_tables(
    session: AsyncSession,
    model: SemanticModel,
    *,
    limit: int,
    offset: int,
    name: str | None = None,
) -> Page:
    conditions = [SemanticTable.model_id == model.id]
    if name:
        conditions.append(SemanticTable.table_name.ilike(f"%{name}%"))
    total = await session.scalar(select(func.count()).select_from(SemanticTable).where(*conditions))
    rows = await session.scalars(
        select(SemanticTable)
        .where(*conditions)
        .order_by(SemanticTable.table_name)
        .limit(limit)
        .offset(offset)
    )
    return Page(list(rows.all()), int(total or 0), limit, offset)


async def create_table(
    session: AsyncSession, model: SemanticModel, payload: TableCreate
) -> SemanticTable:
    table = SemanticTable(tenant_id=model.tenant_id, model_id=model.id, **payload.model_dump())
    session.add(table)
    await _changed(
        session,
        tenant_id=model.tenant_id,
        model_id=model.id,
        action="created",
        resource="semantic_table",
        resource_id=None,
    )
    await _commit(session, conflict_reason="duplicate_table_name")
    await session.refresh(table)
    return table


async def update_table(
    session: AsyncSession, table: SemanticTable, payload: TableUpdate
) -> SemanticTable:
    changes = payload.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(table, field, value)
    await _changed(
        session,
        tenant_id=table.tenant_id,
        model_id=table.model_id,
        action="updated",
        resource="semantic_table",
        resource_id=table.id,
        details={"fields": sorted(changes)},
    )
    await _commit(session, conflict_reason="duplicate_table_name")
    await session.refresh(table)
    return table


async def delete_table(session: AsyncSession, table: SemanticTable) -> None:
    await _changed(
        session,
        tenant_id=table.tenant_id,
        model_id=table.model_id,
        action="deleted",
        resource="semantic_table",
        resource_id=table.id,
    )
    await session.delete(table)
    await session.commit()


# --------------------------------------------------------------------------
# columns
# --------------------------------------------------------------------------
async def list_columns(
    session: AsyncSession,
    table: SemanticTable,
    *,
    limit: int,
    offset: int,
    name: str | None = None,
) -> Page:
    conditions = [SemanticColumn.table_id == table.id]
    if name:
        conditions.append(SemanticColumn.column_name.ilike(f"%{name}%"))
    total = await session.scalar(
        select(func.count()).select_from(SemanticColumn).where(*conditions)
    )
    rows = await session.scalars(
        select(SemanticColumn)
        .where(*conditions)
        .order_by(SemanticColumn.column_name)
        .limit(limit)
        .offset(offset)
    )
    return Page(list(rows.all()), int(total or 0), limit, offset)


async def create_column(
    session: AsyncSession, table: SemanticTable, payload: ColumnCreate
) -> SemanticColumn:
    column = SemanticColumn(tenant_id=table.tenant_id, table_id=table.id, **payload.model_dump())
    session.add(column)
    await _changed(
        session,
        tenant_id=table.tenant_id,
        model_id=table.model_id,
        action="created",
        resource="semantic_column",
        resource_id=None,
        details={"table_id": str(table.id)},
    )
    await _commit(session, conflict_reason="duplicate_column_name")
    await session.refresh(column)
    return column


async def update_column(
    session: AsyncSession, column: SemanticColumn, payload: ColumnUpdate
) -> SemanticColumn:
    changes = payload.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(column, field, value)
    await _changed(
        session,
        tenant_id=column.tenant_id,
        model_id=await _model_id_of_table(session, column.table_id),
        action="updated",
        resource="semantic_column",
        resource_id=column.id,
        details={"fields": sorted(changes)},
    )
    await _commit(session, conflict_reason="duplicate_column_name")
    await session.refresh(column)
    return column


async def delete_column(session: AsyncSession, column: SemanticColumn) -> None:
    await _changed(
        session,
        tenant_id=column.tenant_id,
        model_id=await _model_id_of_table(session, column.table_id),
        action="deleted",
        resource="semantic_column",
        resource_id=column.id,
    )
    await session.delete(column)
    await session.commit()


# --------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------
def _format_of(metric: Metric) -> MetricFormat | None:
    config = metric.format_config or {}
    if not config:
        return None
    return MetricFormat(
        unit=config.get("unit"),
        decimals=config.get("decimals"),
    )


def metric_read(metric: Metric, dimensions: list[MetricDimension]) -> MetricRead:
    return MetricRead(
        id=metric.id,
        model_id=metric.model_id,
        code=metric.code,
        name=metric.name,
        expression_sql=metric.expression_sql,
        aggregation=metric.aggregation,
        time_column=metric.time_column,
        format=_format_of(metric),
        synonyms=list(metric.synonyms or []),
        owner_id=metric.owner_id,
        calibre_note=metric.calibre_note,
        status=metric.status,
        version=metric.version,
        parent_metric_id=metric.parent_metric_id,
        dimensions=[
            MetricDimensionRead(column_id=item.column_id, is_default=item.is_default)
            for item in dimensions
        ],
        created_at=metric.created_at,
        updated_at=metric.updated_at,
    )


async def dimensions_of(session: AsyncSession, metric_id: uuid.UUID) -> list[MetricDimension]:
    rows = await session.scalars(
        select(MetricDimension)
        .where(MetricDimension.metric_id == metric_id)
        .order_by(MetricDimension.created_at)
    )
    return list(rows.all())


async def list_metrics(
    session: AsyncSession,
    model: SemanticModel,
    *,
    limit: int,
    offset: int,
    code: str | None = None,
) -> Page:
    conditions = [Metric.model_id == model.id]
    if code:
        conditions.append(Metric.code.ilike(f"%{code}%"))
    total = await session.scalar(select(func.count()).select_from(Metric).where(*conditions))
    rows = await session.scalars(
        select(Metric).where(*conditions).order_by(Metric.code).limit(limit).offset(offset)
    )
    metrics = list(rows.all())
    return Page(
        [metric_read(item, await dimensions_of(session, item.id)) for item in metrics],
        int(total or 0),
        limit,
        offset,
    )


async def _validate_metric_refs(
    session: AsyncSession,
    model: SemanticModel,
    *,
    owner_id: uuid.UUID | None,
    parent_metric_id: uuid.UUID | None,
    dimensions: list[Any],
) -> None:
    if owner_id is not None:
        owner = await session.scalar(
            select(User).where(User.tenant_id == model.tenant_id, User.id == owner_id)
        )
        if owner is None:
            raise _not_found("metric_owner")
    if parent_metric_id is not None:
        parent = await session.scalar(
            select(Metric).where(
                Metric.tenant_id == model.tenant_id,
                Metric.model_id == model.id,
                Metric.id == parent_metric_id,
            )
        )
        if parent is None:
            raise _not_found("parent_metric")
    for dimension in dimensions:
        column = await session.scalar(
            select(SemanticColumn)
            .join(SemanticTable, SemanticTable.id == SemanticColumn.table_id)
            .where(
                SemanticColumn.tenant_id == model.tenant_id,
                SemanticColumn.id == dimension.column_id,
                SemanticTable.model_id == model.id,
            )
        )
        if column is None:
            raise _not_found("metric_dimension_column")


def _metric_fields(payload: MetricCreate | MetricUpdate) -> dict[str, Any]:
    data = payload.model_dump(exclude_unset=True, exclude={"format", "dimensions"})
    if "format" in payload.model_fields_set:
        metric_format = payload.format
        data["format_config"] = metric_format.model_dump() if metric_format is not None else {}
    return data


async def create_metric(
    session: AsyncSession, model: SemanticModel, payload: MetricCreate
) -> MetricRead:
    await _validate_metric_refs(
        session,
        model,
        owner_id=payload.owner_id,
        parent_metric_id=payload.parent_metric_id,
        dimensions=payload.dimensions,
    )
    metric = Metric(
        tenant_id=model.tenant_id,
        model_id=model.id,
        **_metric_fields(payload),
    )
    session.add(metric)
    await _changed(
        session,
        tenant_id=model.tenant_id,
        model_id=model.id,
        action="created",
        resource="metric",
        resource_id=None,
    )
    await _commit(session, conflict_reason="duplicate_metric_code")
    await session.refresh(metric)
    for dimension in payload.dimensions:
        session.add(
            MetricDimension(
                tenant_id=model.tenant_id,
                metric_id=metric.id,
                column_id=dimension.column_id,
                is_default=dimension.is_default,
            )
        )
    await _commit(session, conflict_reason="duplicate_metric_dimension")
    return metric_read(metric, await dimensions_of(session, metric.id))


async def update_metric(session: AsyncSession, metric: Metric, payload: MetricUpdate) -> MetricRead:
    model = await get_model(session, metric.tenant_id, metric.model_id or uuid.UUID(int=0))
    dimensions = payload.dimensions
    await _validate_metric_refs(
        session,
        model,
        owner_id=payload.owner_id if "owner_id" in payload.model_fields_set else None,
        parent_metric_id=(
            payload.parent_metric_id if "parent_metric_id" in payload.model_fields_set else None
        ),
        dimensions=dimensions or [],
    )
    for field, value in _metric_fields(payload).items():
        setattr(metric, field, value)
    if dimensions is not None:
        existing = await dimensions_of(session, metric.id)
        for item in existing:
            await session.delete(item)
        await session.flush()
        for dimension in dimensions:
            session.add(
                MetricDimension(
                    tenant_id=metric.tenant_id,
                    metric_id=metric.id,
                    column_id=dimension.column_id,
                    is_default=dimension.is_default,
                )
            )
    await _changed(
        session,
        tenant_id=metric.tenant_id,
        model_id=metric.model_id,
        action="updated",
        resource="metric",
        resource_id=metric.id,
        details={"fields": sorted(_metric_fields(payload))},
    )
    await _commit(session, conflict_reason="duplicate_metric_code")
    await session.refresh(metric)
    return metric_read(metric, await dimensions_of(session, metric.id))


async def delete_metric(session: AsyncSession, metric: Metric) -> None:
    await _changed(
        session,
        tenant_id=metric.tenant_id,
        model_id=metric.model_id,
        action="deleted",
        resource="metric",
        resource_id=metric.id,
    )
    await session.delete(metric)
    await session.commit()


# --------------------------------------------------------------------------
# synonyms
# --------------------------------------------------------------------------
async def list_synonyms(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    term: str | None = None,
) -> Page:
    conditions = [
        Synonym.tenant_id == tenant_id,
        Synonym.target_type == target_type,
        Synonym.target_id == target_id,
    ]
    if term:
        conditions.append(Synonym.term.ilike(f"%{term}%"))
    total = await session.scalar(select(func.count()).select_from(Synonym).where(*conditions))
    rows = await session.scalars(
        select(Synonym).where(*conditions).order_by(Synonym.term).limit(limit).offset(offset)
    )
    return Page(list(rows.all()), int(total or 0), limit, offset)


async def create_synonym(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    *,
    term: str,
    weight: float,
) -> Synonym:
    synonym = Synonym(
        tenant_id=tenant_id,
        target_type=target_type,
        target_id=target_id,
        term=term,
        weight=weight,
    )
    session.add(synonym)
    await _changed(
        session,
        tenant_id=tenant_id,
        model_id=None,
        action="created",
        resource="synonym",
        resource_id=None,
        details={"target_type": target_type, "target_id": str(target_id)},
    )
    await _commit(session, conflict_reason="duplicate_synonym")
    await session.refresh(synonym)
    return synonym


async def get_synonym(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    target_type: str,
    target_id: uuid.UUID,
    synonym_id: uuid.UUID,
) -> Synonym:
    synonym = await session.scalar(
        select(Synonym).where(
            Synonym.tenant_id == tenant_id,
            Synonym.target_type == target_type,
            Synonym.target_id == target_id,
            Synonym.id == synonym_id,
        )
    )
    if synonym is None:
        raise _not_found("synonym")
    return synonym


async def update_synonym(
    session: AsyncSession, synonym: Synonym, *, term: str | None, weight: float | None
) -> Synonym:
    if term is not None:
        synonym.term = term
    if weight is not None:
        synonym.weight = weight
    await _changed(
        session,
        tenant_id=synonym.tenant_id,
        model_id=None,
        action="updated",
        resource="synonym",
        resource_id=synonym.id,
        details={"target_type": synonym.target_type, "target_id": str(synonym.target_id)},
    )
    await _commit(session, conflict_reason="duplicate_synonym")
    await session.refresh(synonym)
    return synonym


async def delete_synonym(session: AsyncSession, synonym: Synonym) -> None:
    await _changed(
        session,
        tenant_id=synonym.tenant_id,
        model_id=None,
        action="deleted",
        resource="synonym",
        resource_id=synonym.id,
        details={"target_type": synonym.target_type, "target_id": str(synonym.target_id)},
    )
    await session.delete(synonym)
    await session.commit()


# --------------------------------------------------------------------------
# validation / graph
# --------------------------------------------------------------------------
def _issue(code: str, path: str, message: str) -> ValidationIssue:
    return ValidationIssue(code=code, path=path, message=message)


async def _load_model_snapshot(
    session: AsyncSession, tenant_id: uuid.UUID, model_id: uuid.UUID
) -> tuple[SemanticModel, Datasource, list[SemanticTable], list[SemanticColumn], list[Metric]]:
    model = await get_model(session, tenant_id, model_id)
    datasource = await _ensure_datasource(session, tenant_id, model.datasource_id)
    tables = list(
        (
            await session.scalars(
                select(SemanticTable)
                .where(SemanticTable.model_id == model.id)
                .order_by(SemanticTable.table_name)
            )
        ).all()
    )
    columns = list(
        (
            await session.scalars(
                select(SemanticColumn)
                .join(SemanticTable, SemanticTable.id == SemanticColumn.table_id)
                .where(SemanticTable.model_id == model.id)
                .order_by(SemanticColumn.column_name)
            )
        ).all()
    )
    metrics = list(
        (
            await session.scalars(
                select(Metric).where(Metric.model_id == model.id).order_by(Metric.code)
            )
        ).all()
    )
    return model, datasource, tables, columns, metrics


async def validate_model(
    session: AsyncSession, tenant_id: uuid.UUID, model_id: uuid.UUID
) -> tuple[list[ValidationIssue], list[ValidationIssue]]:
    """Single validation function reused by publish gating in M1 block 3."""
    model, datasource, tables, columns, metrics = await _load_model_snapshot(
        session, tenant_id, model_id
    )
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    if model.dialect != datasource.dialect:
        errors.append(
            _issue(
                "dialect_mismatch",
                f"model:{model.name}",
                f"model dialect {model.dialect} != datasource dialect {datasource.dialect}",
            )
        )

    table_by_name = {item.table_name: item for item in tables}
    columns_by_table: dict[uuid.UUID, dict[str, SemanticColumn]] = {}
    for column in columns:
        columns_by_table.setdefault(column.table_id, {})[column.column_name] = column
        if column.pii_level != "L0" and not column.mask_rule:
            errors.append(
                _issue(
                    "pii_mask_required",
                    f"column:{column.column_name}",
                    f"pii_level {column.pii_level} requires mask_rule",
                )
            )
    for table in tables:
        if table.is_visible and not columns_by_table.get(table.id):
            warnings.append(
                _issue(
                    "table_without_columns",
                    f"table:{table.table_name}",
                    "visible table has no columns",
                )
            )
        for pk in table.pk_columns or []:
            if pk not in columns_by_table.get(table.id, {}):
                errors.append(
                    _issue(
                        "pk_column_missing",
                        f"table:{table.table_name}",
                        f"pk column {pk} does not exist",
                    )
                )

    for metric in metrics:
        path = f"metric:{metric.code}"
        if metric.owner_id is None:
            errors.append(_issue("metric_owner_required", path, "metric has no owner"))
        if not metric.calibre_note:
            errors.append(_issue("metric_calibre_required", path, "metric has no calibre_note"))
        for table_name, column_name in _IDENTIFIER_REF.findall(metric.expression_sql):
            table_ref = table_by_name.get(table_name)
            if table_ref is None:
                errors.append(
                    _issue(
                        "expression_table_missing",
                        path,
                        f"expression references unknown table {table_name}",
                    )
                )
                continue
            if not table_ref.is_visible:
                errors.append(
                    _issue(
                        "expression_table_invisible",
                        path,
                        f"expression references invisible table {table_name}",
                    )
                )
            column_ref = columns_by_table.get(table_ref.id, {}).get(column_name)
            if column_ref is None:
                errors.append(
                    _issue(
                        "expression_column_missing",
                        path,
                        f"expression references unknown column {table_name}.{column_name}",
                    )
                )
            elif not table_ref.is_visible:
                errors.append(
                    _issue(
                        "expression_column_invisible",
                        path,
                        f"expression references invisible table {table_name}",
                    )
                )
        if metric.time_column:
            time_table, separator, time_name = metric.time_column.partition(".")
            if not separator:
                errors.append(
                    _issue(
                        "time_column_invalid",
                        path,
                        "time_column must be table.column",
                    )
                )
            else:
                time_table_obj = table_by_name.get(time_table)
                time_column = (
                    columns_by_table.get(time_table_obj.id, {}).get(time_name)
                    if time_table_obj
                    else None
                )
                if time_table_obj is None or time_column is None or not time_table_obj.is_visible:
                    errors.append(
                        _issue(
                            "time_column_missing",
                            path,
                            f"time_column {metric.time_column} is not visible in this model",
                        )
                    )
        dimensions = await dimensions_of(session, metric.id)
        for dimension in dimensions:
            dimension_column = next(
                (item for item in columns if item.id == dimension.column_id), None
            )
            if dimension_column is None:
                errors.append(
                    _issue(
                        "metric_dimension_missing",
                        path,
                        "metric dimension is outside this model",
                    )
                )
            elif not dimension_column.is_filterable:
                warnings.append(
                    _issue(
                        "metric_dimension_not_filterable",
                        path,
                        f"dimension {dimension_column.column_name} is not filterable",
                    )
                )
    return errors, warnings


def _expression_refs(expression: str) -> list[str]:
    return [f"{table}.{column}" for table, column in _IDENTIFIER_REF.findall(expression)]


async def model_graph(
    session: AsyncSession, tenant_id: uuid.UUID, model_id: uuid.UUID
) -> GraphResponse:
    model, _datasource, tables, columns, metrics = await _load_model_snapshot(
        session, tenant_id, model_id
    )
    table_by_id = {table.id: table for table in tables}
    column_by_id = {column.id: column for column in columns}
    metric_ids = [metric.id for metric in metrics]
    dimensions = (
        list(
            (
                await session.scalars(
                    select(MetricDimension).where(MetricDimension.metric_id.in_(metric_ids))
                )
            ).all()
        )
        if metric_ids
        else []
    )
    lineage_rows = (
        list(
            (
                await session.scalars(
                    select(MetricLineage).where(MetricLineage.metric_id.in_(metric_ids))
                )
            ).all()
        )
        if metric_ids
        else []
    )

    graph_metrics: list[GraphMetric] = []
    for metric in metrics:
        by_table: dict[uuid.UUID, set[uuid.UUID]] = {}
        for dimension in dimensions:
            if dimension.metric_id != metric.id:
                continue
            column = column_by_id.get(dimension.column_id)
            if column is not None:
                by_table.setdefault(column.table_id, set()).add(column.id)
        expression_refs = _expression_refs(metric.expression_sql)
        for reference in expression_refs:
            table_name, _, column_name = reference.partition(".")
            ref_table = next((item for item in tables if item.table_name == table_name), None)
            ref_column = next(
                (
                    item
                    for item in columns
                    if ref_table is not None
                    and item.table_id == ref_table.id
                    and item.column_name == column_name
                ),
                None,
            )
            if ref_table is not None and ref_column is not None:
                by_table.setdefault(ref_table.id, set()).add(ref_column.id)
        graph_metrics.append(
            GraphMetric(
                metric_id=metric.id,
                code=metric.code,
                tables=[
                    GraphTableRef(
                        table_id=table_id,
                        table_name=table_by_id[table_id].table_name,
                        columns=sorted(columns_for_table),
                    )
                    for table_id, columns_for_table in by_table.items()
                ],
                expression_refs=expression_refs,
                lineage=[
                    {
                        "source_type": item.source_type,
                        "source_id": str(item.source_id) if item.source_id else None,
                        "source_ref": item.source_ref,
                        "relation": item.relation,
                    }
                    for item in lineage_rows
                    if item.metric_id == metric.id
                ],
            )
        )
    return GraphResponse(
        model=SemanticModelRead.model_validate(model),
        metrics=graph_metrics,
        tables=[TableRead.model_validate(item) for item in tables],
        lineage=[
            {
                "metric_id": str(item.metric_id),
                "source_type": item.source_type,
                "source_id": str(item.source_id) if item.source_id else None,
                "source_ref": item.source_ref,
                "relation": item.relation,
            }
            for item in lineage_rows
        ],
    )


def validation_error(errors: list[ValidationIssue]) -> SemanticValidationError:
    return SemanticValidationError(
        "Semantic model is not publishable",
        details={"errors": [item.model_dump() for item in errors]},
    )


__all__ = [
    "ColumnRead",
    "ErrorCode",
    "MetricRead",
    "Page",
    "SemanticModelRead",
    "create_column",
    "create_metric",
    "create_model",
    "create_synonym",
    "create_table",
    "delete_column",
    "delete_metric",
    "delete_model",
    "delete_synonym",
    "delete_table",
    "get_column",
    "get_metric",
    "get_model",
    "get_synonym",
    "get_table",
    "list_columns",
    "list_metrics",
    "list_models",
    "list_synonyms",
    "list_tables",
    "metric_read",
    "model_graph",
    "update_column",
    "update_metric",
    "update_model",
    "update_synonym",
    "update_table",
    "validate_model",
    "validation_error",
]
