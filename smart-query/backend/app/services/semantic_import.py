"""YAML / CSV semantic import: parse first, diff, then apply atomically."""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass, field
from typing import Any, NoReturn

import yaml
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import SemanticImportError
from app.models.rbac import User
from app.models.semantic import (
    Datasource,
    Metric,
    MetricDimension,
    SemanticColumn,
    SemanticModel,
    SemanticTable,
)
from app.outbox.service import enqueue_semantic_changed
from app.schemas.semantic import (
    ImportCreated,
    ImportRequest,
    ImportResponse,
    ImportUpdated,
    ValidationIssue,
)

TABLE_HEADERS = (
    "table_name",
    "business_name",
    "comment",
    "grain",
    "pk_columns",
    "is_visible",
    "tenant_filter_column",
)
COLUMN_HEADERS = (
    "table_name",
    "column_name",
    "data_type",
    "business_name",
    "description",
    "semantic_type",
    "is_filterable",
    "pii_level",
    "mask_rule",
    "enum_values",
    "synonyms",
)
METRIC_HEADERS = (
    "code",
    "name",
    "expression_sql",
    "aggregation",
    "time_column",
    "format_unit",
    "format_decimals",
    "owner",
    "calibre_note",
    "status",
    "synonyms",
    "dimensions",
)


@dataclass(slots=True)
class ColumnSpec:
    column_name: str
    data_type: str
    business_name: str
    description: str | None = None
    semantic_type: str = "text"
    is_filterable: bool = True
    pii_level: str = "L0"
    mask_rule: str | None = None
    enum_values: list[Any] = field(default_factory=list)
    synonyms: list[str] = field(default_factory=list)

    def values(self) -> dict[str, Any]:
        return {
            "column_name": self.column_name,
            "data_type": self.data_type,
            "business_name": self.business_name,
            "description": self.description,
            "semantic_type": self.semantic_type,
            "is_filterable": self.is_filterable,
            "pii_level": self.pii_level,
            "mask_rule": self.mask_rule,
            "enum_values": self.enum_values,
            "synonyms": self.synonyms,
        }


@dataclass(slots=True)
class TableSpec:
    table_name: str
    business_name: str
    comment: str | None = None
    grain: str | None = None
    pk_columns: list[str] = field(default_factory=list)
    is_visible: bool = True
    tenant_filter_column: str | None = None
    columns: list[ColumnSpec] = field(default_factory=list)

    def values(self) -> dict[str, Any]:
        return {
            "table_name": self.table_name,
            "business_name": self.business_name,
            "comment": self.comment,
            "grain": self.grain,
            "pk_columns": self.pk_columns,
            "is_visible": self.is_visible,
            "tenant_filter_column": self.tenant_filter_column,
        }


@dataclass(slots=True)
class MetricSpec:
    code: str
    name: str
    expression_sql: str
    aggregation: str | None = None
    time_column: str | None = None
    format_unit: str | None = None
    format_decimals: int | None = None
    owner: str | None = None
    calibre_note: str | None = None
    status: str = "draft"
    synonyms: list[str] = field(default_factory=list)
    dimensions: list[tuple[str, bool]] = field(default_factory=list)

    def values(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "expression_sql": self.expression_sql,
            "aggregation": self.aggregation,
            "time_column": self.time_column,
            "format_config": {
                "unit": self.format_unit,
                "decimals": self.format_decimals,
            }
            if self.format_unit is not None or self.format_decimals is not None
            else {},
            "synonyms": self.synonyms,
            "calibre_note": self.calibre_note,
            "status": self.status,
        }


@dataclass(slots=True)
class ModelSpec:
    name: str | None = None
    description: str | None = None
    dialect: str | None = None
    schema_name: str | None = None
    datasource_code: str | None = None


@dataclass(slots=True)
class ParsedImport:
    model: ModelSpec
    tables: list[TableSpec]
    metrics: list[MetricSpec]


def _error(code: str, path: str, message: str) -> ValidationIssue:
    return ValidationIssue(code=code, path=path, message=message, severity="error")


def _kind_counts(items: list[ImportCreated] | list[ImportUpdated]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.kind] = counts.get(item.kind, 0) + 1
    return counts


def _raise(errors: list[ValidationIssue]) -> NoReturn:
    raise SemanticImportError(
        "Semantic import rejected",
        details={"errors": [item.model_dump() for item in errors]},
    )


def _as_bool(value: Any, path: str, errors: list[ValidationIssue]) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or str(value).strip() == "":
        return True
    text = str(value).strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    errors.append(_error("invalid_boolean", path, f"{value!r} is not a boolean"))
    return True


def _split_list(value: Any, path: str, errors: list[ValidationIssue]) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    assert isinstance(value, str)
    if "," in value and "|" not in value:
        errors.append(
            _error("list_separator", path, "list fields must be separated by '|', not ','")
        )
        return []
    return [item.strip() for item in value.split("|") if item.strip()]


def _mapping(value: Any, path: str, errors: list[ValidationIssue]) -> dict[str, Any]:
    if not isinstance(value, dict):
        errors.append(_error("invalid_object", path, "expected a mapping"))
        return {}
    return {str(key): item for key, item in value.items()}


def _required_text(
    data: dict[str, Any], key: str, path: str, errors: list[ValidationIssue], *aliases: str
) -> str:
    for candidate in (key, *aliases):
        value = data.get(candidate)
        if value is not None and str(value).strip():
            return str(value).strip()
    errors.append(_error("missing_field", f"{path}.{key}", f"{key} is required"))
    return ""


def _column_from_mapping(
    data: dict[str, Any], path: str, errors: list[ValidationIssue]
) -> ColumnSpec | None:
    name = _required_text(data, "column_name", path, errors, "name")
    data_type = _required_text(data, "data_type", path, errors)
    if not name or not data_type:
        return None
    semantic_type = str(data.get("semantic_type") or "text").strip()
    pii_level = str(data.get("pii_level") or "L0").strip()
    if semantic_type not in {"dimension", "time", "measure", "id", "text"}:
        errors.append(_error("invalid_semantic_type", f"{path}.semantic_type", semantic_type))
    if pii_level not in {"L0", "L1", "L2", "L3"}:
        errors.append(_error("invalid_pii_level", f"{path}.pii_level", pii_level))
    enum_values = data.get("enum_values") or []
    if isinstance(enum_values, str):
        enum_values = _split_list(enum_values, f"{path}.enum_values", errors)
    if not isinstance(enum_values, list):
        errors.append(_error("invalid_list", f"{path}.enum_values", "expected a list"))
        enum_values = []
    return ColumnSpec(
        column_name=name,
        data_type=data_type,
        business_name=str(data.get("business_name") or name).strip(),
        description=str(data["description"]) if data.get("description") else None,
        semantic_type=semantic_type,
        is_filterable=_as_bool(data.get("is_filterable", True), f"{path}.is_filterable", errors),
        pii_level=pii_level,
        mask_rule=str(data["mask_rule"]) if data.get("mask_rule") else None,
        enum_values=enum_values,
        synonyms=_split_list(data.get("synonyms"), f"{path}.synonyms", errors),
    )


def _metric_from_mapping(
    data: dict[str, Any], path: str, errors: list[ValidationIssue]
) -> MetricSpec | None:
    code = _required_text(data, "code", path, errors)
    expression_sql = _required_text(data, "expression_sql", path, errors)
    if not code or not expression_sql:
        return None
    metric_format = data.get("format")
    unit: str | None = None
    decimals: int | None = None
    if isinstance(metric_format, dict):
        unit = str(metric_format["unit"]) if metric_format.get("unit") is not None else None
        decimals = _int_or_none(metric_format.get("decimals"), f"{path}.format.decimals", errors)
    elif metric_format is not None:
        errors.append(_error("invalid_format", f"{path}.format", "expected a mapping"))
    dimensions: list[tuple[str, bool]] = []
    raw_dimensions = data.get("dimensions") or []
    if not isinstance(raw_dimensions, list):
        errors.append(_error("invalid_list", f"{path}.dimensions", "expected a list"))
        raw_dimensions = []
    for index, item in enumerate(raw_dimensions):
        dim_path = f"{path}.dimensions[{index}]"
        if isinstance(item, str):
            reference, separator, marker = item.strip().rpartition(":")
            if separator and marker == "default":
                dimensions.append((reference, True))
            else:
                dimensions.append((item.strip(), False))
        elif isinstance(item, dict):
            ref = item.get("column") or item.get("column_ref") or item.get("name")
            if not ref:
                errors.append(_error("missing_field", f"{dim_path}.column", "column is required"))
                continue
            dimensions.append(
                (str(ref).strip(), _as_bool(item.get("is_default", False), dim_path, errors))
            )
        else:
            errors.append(_error("invalid_object", dim_path, "expected string or mapping"))
    return MetricSpec(
        code=code,
        name=str(data.get("name") or code).strip(),
        expression_sql=expression_sql,
        aggregation=str(data["aggregation"]) if data.get("aggregation") else None,
        time_column=str(data["time_column"]) if data.get("time_column") else None,
        format_unit=unit,
        format_decimals=decimals,
        owner=str(data["owner"]) if data.get("owner") else None,
        calibre_note=str(data["calibre_note"]) if data.get("calibre_note") else None,
        status=str(data.get("status") or "draft").strip(),
        synonyms=_split_list(data.get("synonyms"), f"{path}.synonyms", errors),
        dimensions=dimensions,
    )


def _int_or_none(value: Any, path: str, errors: list[ValidationIssue]) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        errors.append(_error("invalid_integer", path, f"{value!r} is not an integer"))
        return None


def _table_from_mapping(
    data: dict[str, Any], path: str, errors: list[ValidationIssue]
) -> TableSpec | None:
    table_name = _required_text(data, "table_name", path, errors, "name")
    if not table_name:
        return None
    columns: list[ColumnSpec] = []
    raw_columns = data.get("columns") or []
    if not isinstance(raw_columns, list):
        errors.append(_error("invalid_list", f"{path}.columns", "expected a list"))
        raw_columns = []
    for index, item in enumerate(raw_columns):
        mapping = _mapping(item, f"{path}.columns[{index}]", errors)
        column = _column_from_mapping(mapping, f"{path}.columns[{index}]", errors)
        if column is not None:
            columns.append(column)
    return TableSpec(
        table_name=table_name,
        business_name=str(data.get("business_name") or table_name).strip(),
        comment=str(data["comment"]) if data.get("comment") else None,
        grain=str(data["grain"]) if data.get("grain") else None,
        pk_columns=_split_list(data.get("pk_columns"), f"{path}.pk_columns", errors),
        is_visible=_as_bool(data.get("is_visible", True), f"{path}.is_visible", errors),
        tenant_filter_column=(
            str(data["tenant_filter_column"]) if data.get("tenant_filter_column") else None
        ),
        columns=columns,
    )


def parse_yaml(content: str) -> ParsedImport:
    errors: list[ValidationIssue] = []
    try:
        document = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        _raise([_error("yaml_syntax", "$", f"invalid YAML: {exc}")])
    if not isinstance(document, dict):
        _raise([_error("yaml_shape", "$", "YAML root must be a mapping")])
    document = {str(key): value for key, value in document.items()}
    model_data = _mapping(document.get("model"), "model", errors)
    model = ModelSpec(
        name=str(model_data["name"]).strip() if model_data.get("name") else None,
        description=str(model_data["description"]) if model_data.get("description") else None,
        dialect=str(model_data["dialect"]).strip() if model_data.get("dialect") else None,
        schema_name=str(model_data["schema_name"]) if model_data.get("schema_name") else None,
        datasource_code=(
            str(document["datasource_code"]).strip() if document.get("datasource_code") else None
        ),
    )
    if not model.datasource_code:
        errors.append(_error("missing_field", "datasource_code", "datasource_code is required"))
    if model.dialect is not None and model.dialect not in {"pg", "doris"}:
        errors.append(_error("invalid_dialect", "model.dialect", model.dialect))

    tables: list[TableSpec] = []
    raw_tables = document.get("tables") or []
    if not isinstance(raw_tables, list):
        errors.append(_error("invalid_list", "tables", "tables must be a list"))
        raw_tables = []
    for index, item in enumerate(raw_tables):
        data = _mapping(item, f"tables[{index}]", errors)
        table = _table_from_mapping(data, f"tables[{index}]", errors)
        if table is not None:
            tables.append(table)

    metrics: list[MetricSpec] = []
    raw_metrics = document.get("metrics") or []
    if not isinstance(raw_metrics, list):
        errors.append(_error("invalid_list", "metrics", "metrics must be a list"))
        raw_metrics = []
    for index, item in enumerate(raw_metrics):
        data = _mapping(item, f"metrics[{index}]", errors)
        metric = _metric_from_mapping(data, f"metrics[{index}]", errors)
        if metric is not None:
            metrics.append(metric)

    if errors:
        _raise(errors)
    return ParsedImport(model=model, tables=tables, metrics=metrics)


def _csv_rows(
    content: str, headers: tuple[str, ...], label: str, errors: list[ValidationIssue]
) -> list[dict[str, str]]:
    text = content.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    actual = tuple(name.strip() for name in (reader.fieldnames or []))
    if actual != headers:
        errors.append(
            _error(
                "invalid_headers",
                label,
                f"expected headers {','.join(headers)}; got {','.join(actual)}",
            )
        )
        return []
    return [{key: (row.get(key) or "").strip() for key in headers} for row in reader]


def parse_csv(*, tables: str | None, columns: str | None, metrics: str | None) -> ParsedImport:
    errors: list[ValidationIssue] = []
    for label, content in (
        ("tables.csv", tables),
        ("columns.csv", columns),
        ("metrics.csv", metrics),
    ):
        if content is None:
            errors.append(_error("missing_file", label, f"{label} is required for CSV import"))
    if errors:
        _raise(errors)
    assert tables is not None and columns is not None and metrics is not None

    table_specs: dict[str, TableSpec] = {}
    for index, row in enumerate(_csv_rows(tables, TABLE_HEADERS, "tables.csv", errors)):
        table = _table_from_mapping(row, f"tables.csv[{index}]", errors)
        if table is not None:
            table_specs[table.table_name] = table

    for index, row in enumerate(_csv_rows(columns, COLUMN_HEADERS, "columns.csv", errors)):
        path = f"columns.csv[{index}]"
        table_name = _required_text(row, "table_name", path, errors)
        column = _column_from_mapping(row, path, errors)
        if not table_name or column is None:
            continue
        table = table_specs.get(table_name)
        if table is None:
            errors.append(
                _error(
                    "unknown_table",
                    f"{path}.table_name",
                    f"column refers to unknown table {table_name}",
                )
            )
            continue
        table.columns.append(column)

    metric_specs: list[MetricSpec] = []
    for index, row in enumerate(_csv_rows(metrics, METRIC_HEADERS, "metrics.csv", errors)):
        path = f"metrics.csv[{index}]"
        data: dict[str, Any] = dict(row)
        data["format"] = {
            "unit": row.get("format_unit") or None,
            "decimals": row.get("format_decimals") or None,
        }
        data["dimensions"] = _split_list(row.get("dimensions"), f"{path}.dimensions", errors)
        metric = _metric_from_mapping(data, path, errors)
        if metric is not None:
            metric_specs.append(metric)

    if errors:
        _raise(errors)
    return ParsedImport(model=ModelSpec(), tables=list(table_specs.values()), metrics=metric_specs)


def parse_import(payload: ImportRequest) -> ParsedImport:
    if payload.format == "yaml":
        if payload.content is None:
            _raise([_error("missing_field", "content", "YAML content is required")])
        return parse_yaml(payload.content)
    return parse_csv(
        tables=payload.tables,
        columns=payload.columns,
        metrics=payload.metrics,
    )


def _diff(before: dict[str, Any], after: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    changed_before: dict[str, Any] = {}
    changed_after: dict[str, Any] = {}
    for key, value in after.items():
        if before.get(key) != value:
            changed_before[key] = before.get(key)
            changed_after[key] = value
    return changed_before, changed_after


def _table_values(table: SemanticTable) -> dict[str, Any]:
    return {
        "table_name": table.table_name,
        "business_name": table.business_name,
        "comment": table.comment,
        "grain": table.grain,
        "pk_columns": list(table.pk_columns or []),
        "is_visible": table.is_visible,
        "tenant_filter_column": table.tenant_filter_column,
    }


def _column_values(column: SemanticColumn) -> dict[str, Any]:
    return {
        "column_name": column.column_name,
        "data_type": column.data_type,
        "business_name": column.business_name,
        "description": column.description,
        "semantic_type": column.semantic_type,
        "is_filterable": column.is_filterable,
        "pii_level": column.pii_level,
        "mask_rule": column.mask_rule,
        "enum_values": list(column.enum_values or []),
        "synonyms": list(column.synonyms or []),
    }


def _metric_values(metric: Metric) -> dict[str, Any]:
    return {
        "code": metric.code,
        "name": metric.name,
        "expression_sql": metric.expression_sql,
        "aggregation": metric.aggregation,
        "time_column": metric.time_column,
        "format_config": metric.format_config or {},
        "synonyms": list(metric.synonyms or []),
        "calibre_note": metric.calibre_note,
        "status": metric.status,
        "owner_id": metric.owner_id,
    }


async def _resolve_datasource(session: AsyncSession, tenant_id: uuid.UUID, code: str) -> Datasource:
    datasource = await session.scalar(
        select(Datasource).where(Datasource.tenant_id == tenant_id, Datasource.code == code)
    )
    if datasource is None:
        _raise([_error("unknown_datasource", "datasource_code", code)])
    return datasource


async def _resolve_owner(
    session: AsyncSession, tenant_id: uuid.UUID, owner: str | None
) -> uuid.UUID | None:
    if not owner:
        return None
    user = await session.scalar(
        select(User).where(
            User.tenant_id == tenant_id,
            (User.username == owner) | (User.email == owner),
        )
    )
    if user is None:
        _raise([_error("unknown_owner", "owner", owner)])
    return user.id


async def _resolve_dimension(
    table_by_name: dict[str, SemanticTable],
    column_by_table: dict[uuid.UUID, dict[str, SemanticColumn]],
    reference: str,
) -> SemanticColumn | None:
    table_name, separator, column_name = reference.partition(".")
    if not separator:
        matches = [
            columns[reference] for columns in column_by_table.values() if reference in columns
        ]
        return matches[0] if len(matches) == 1 else None
    table = table_by_name.get(table_name)
    if table is None:
        return None
    return column_by_table.get(table.id, {}).get(column_name)


async def import_semantic(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    model: SemanticModel,
    payload: ImportRequest,
) -> ImportResponse:
    """Parse everything before touching the session; apply in one commit."""
    parsed = parse_import(payload)
    errors: list[ValidationIssue] = []

    if payload.format == "yaml":
        assert parsed.model.datasource_code is not None
        datasource = await _resolve_datasource(session, tenant_id, parsed.model.datasource_code)
        if parsed.model.dialect and parsed.model.dialect != datasource.dialect:
            errors.append(
                _error(
                    "dialect_mismatch",
                    "model.dialect",
                    f"{parsed.model.dialect} != datasource {datasource.dialect}",
                )
            )
        updates: dict[str, Any] = {"datasource_id": datasource.id}
        if parsed.model.name:
            updates["name"] = parsed.model.name
        if parsed.model.description is not None:
            updates["description"] = parsed.model.description
        updates["dialect"] = parsed.model.dialect or datasource.dialect
        if parsed.model.schema_name is not None:
            updates["schema_name"] = parsed.model.schema_name

    owner_ids: dict[str, uuid.UUID | None] = {}
    for metric in parsed.metrics:
        if metric.owner:
            owner_ids[metric.owner] = await _resolve_owner(session, tenant_id, metric.owner)
    if errors:
        _raise(errors)

    tables_now = {
        item.table_name: item
        for item in (
            await session.scalars(select(SemanticTable).where(SemanticTable.model_id == model.id))
        ).all()
    }
    columns_now: dict[uuid.UUID, dict[str, SemanticColumn]] = {}
    for column in (
        await session.scalars(
            select(SemanticColumn)
            .join(SemanticTable, SemanticTable.id == SemanticColumn.table_id)
            .where(SemanticTable.model_id == model.id)
        )
    ).all():
        columns_now.setdefault(column.table_id, {})[column.column_name] = column
    metrics_now = {
        item.code: item
        for item in (await session.scalars(select(Metric).where(Metric.model_id == model.id))).all()
    }

    created: list[ImportCreated] = []
    updated: list[ImportUpdated] = []
    unchanged: list[str] = []
    if payload.format == "yaml":
        before, after = _diff(
            {
                "name": model.name,
                "description": model.description,
                "dialect": model.dialect,
                "schema_name": model.schema_name,
                "datasource_id": model.datasource_id,
            },
            updates,
        )
        if before:
            updated.append(
                ImportUpdated(kind="model", key=model.name, id=model.id, before=before, after=after)
            )
            if not payload.dry_run:
                for key, value in after.items():
                    setattr(model, key, value)
        else:
            unchanged.append(f"model:{model.name}")

    planned_columns: set[str] = {
        f"{spec.table_name}.{column.column_name}"
        for spec in parsed.tables
        for column in spec.columns
    }
    table_objs: dict[str, SemanticTable] = dict(tables_now)
    column_objs: dict[str, SemanticColumn] = {
        f"{table.table_name}.{column.column_name}": column
        for table in tables_now.values()
        for column in columns_now.get(table.id, {}).values()
    }

    for spec in parsed.tables:
        existing = table_objs.get(spec.table_name)
        if existing is None:
            created.append(ImportCreated(kind="table", key=spec.table_name))
            if not payload.dry_run:
                table = SemanticTable(tenant_id=tenant_id, model_id=model.id, **spec.values())
                session.add(table)
                await session.flush()
                table_objs[spec.table_name] = table
                columns_now[table.id] = {}
        else:
            before, after = _diff(_table_values(existing), spec.values())
            if before:
                updated.append(
                    ImportUpdated(
                        kind="table",
                        key=spec.table_name,
                        id=existing.id,
                        before=before,
                        after=after,
                    )
                )
                if not payload.dry_run:
                    for key, value in after.items():
                        setattr(existing, key, value)
            else:
                unchanged.append(f"table:{spec.table_name}")
        for column_spec in spec.columns:
            key = f"{spec.table_name}.{column_spec.column_name}"
            planned_table = table_objs.get(spec.table_name)
            if planned_table is None:
                # Dry run of a table that would be created in this import.
                created.append(ImportCreated(kind="column", key=key))
                continue
            planned_column = columns_now.get(planned_table.id, {}).get(column_spec.column_name)
            if planned_column is None:
                created.append(ImportCreated(kind="column", key=key))
                if not payload.dry_run:
                    new_column = SemanticColumn(
                        tenant_id=tenant_id, table_id=planned_table.id, **column_spec.values()
                    )
                    session.add(new_column)
                    await session.flush()
                    columns_now.setdefault(planned_table.id, {})[column_spec.column_name] = (
                        new_column
                    )
                    column_objs[key] = new_column
            else:
                before, after = _diff(_column_values(planned_column), column_spec.values())
                if before:
                    updated.append(
                        ImportUpdated(
                            kind="column",
                            key=key,
                            id=planned_column.id,
                            before=before,
                            after=after,
                        )
                    )
                    if not payload.dry_run:
                        for attr, value in after.items():
                            setattr(planned_column, attr, value)
                else:
                    unchanged.append(f"column:{key}")

    metric_objs: dict[str, Metric] = dict(metrics_now)
    for metric_spec in parsed.metrics:
        existing_metric = metric_objs.get(metric_spec.code)
        values = metric_spec.values()
        values.pop("code", None)
        if metric_spec.owner:
            values["owner_id"] = owner_ids[metric_spec.owner]
        if existing_metric is None:
            created.append(ImportCreated(kind="metric", key=metric_spec.code))
            if not payload.dry_run:
                new_metric = Metric(
                    tenant_id=tenant_id,
                    model_id=model.id,
                    code=metric_spec.code,
                    **values,
                )
                session.add(new_metric)
                await session.flush()
                metric_objs[metric_spec.code] = new_metric
        else:
            before, after = _diff(_metric_values(existing_metric), values)
            if before:
                updated.append(
                    ImportUpdated(
                        kind="metric",
                        key=metric_spec.code,
                        id=existing_metric.id,
                        before=before,
                        after=after,
                    )
                )
                if not payload.dry_run:
                    for attr, value in after.items():
                        setattr(existing_metric, attr, value)
            else:
                unchanged.append(f"metric:{metric_spec.code}")

        if metric_spec.dimensions:
            dim_metric = metric_objs.get(metric_spec.code)
            resolved: list[tuple[uuid.UUID, bool]] = []
            for reference, is_default in metric_spec.dimensions:
                dimension_column = await _resolve_dimension(table_objs, columns_now, reference)
                if dimension_column is None and (
                    reference in planned_columns
                    or any(key.endswith(f".{reference}") for key in planned_columns)
                ):
                    continue
                if dimension_column is None:
                    errors.append(
                        _error(
                            "unknown_dimension",
                            f"metric:{metric_spec.code}.dimensions",
                            reference,
                        )
                    )
                else:
                    resolved.append((dimension_column.id, is_default))
            if errors:
                continue
            if not payload.dry_run and dim_metric is not None:
                for old in (
                    await session.scalars(
                        select(MetricDimension).where(MetricDimension.metric_id == dim_metric.id)
                    )
                ).all():
                    await session.delete(old)
                await session.flush()
                for column_id, is_default in resolved:
                    session.add(
                        MetricDimension(
                            tenant_id=tenant_id,
                            metric_id=dim_metric.id,
                            column_id=column_id,
                            is_default=is_default,
                        )
                    )

    if errors:
        await session.rollback()
        _raise(errors)

    if payload.dry_run:
        await session.rollback()
        return ImportResponse(
            dry_run=True,
            applied=False,
            created=created,
            updated=updated,
            unchanged=unchanged,
        )

    if created or updated:
        await enqueue_semantic_changed(
            session,
            tenant_id=tenant_id,
            model_id=model.id,
            action="imported",
            resource="semantic_import",
            resource_id=model.id,
            details={
                "format": payload.format,
                "created": len(created),
                "updated": len(updated),
                "unchanged": len(unchanged),
                "created_kinds": _kind_counts(created),
                "updated_kinds": _kind_counts(updated),
            },
        )

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        _raise([_error("unique_conflict", "$", "import violates a uniqueness constraint")])
    return ImportResponse(
        dry_run=False,
        applied=True,
        created=created,
        updated=updated,
        unchanged=unchanged,
    )
