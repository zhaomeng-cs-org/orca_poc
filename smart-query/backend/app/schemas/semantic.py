"""Semantic layer, metric, synonym, import, validation and graph contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Dialect = Literal["pg", "doris"]
ModelStatus = Literal["draft", "active", "archived"]
MetricStatus = Literal["draft", "approved", "deprecated"]
SemanticType = Literal["dimension", "time", "measure", "id", "text"]
PiiLevel = Literal["L0", "L1", "L2", "L3"]
TargetType = Literal["table", "column", "metric"]
ImportFormat = Literal["yaml", "csv"]

NAME_PATTERN = r"^[a-z][a-z0-9_]{0,127}$"


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SemanticModelCreate(_Base):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    datasource_id: uuid.UUID
    dialect: Dialect
    schema_name: str | None = Field(default=None, max_length=128)
    status: ModelStatus = "draft"


class SemanticModelUpdate(_Base):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    datasource_id: uuid.UUID | None = None
    dialect: Dialect | None = None
    schema_name: str | None = Field(default=None, max_length=128)
    status: ModelStatus | None = None


class SemanticModelRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    datasource_id: uuid.UUID
    dialect: Dialect
    schema_name: str | None
    version: int
    status: ModelStatus
    created_at: datetime
    updated_at: datetime


class TableCreate(_Base):
    table_name: str = Field(min_length=1, max_length=128)
    business_name: str = Field(min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=2000)
    grain: str | None = Field(default=None, max_length=255)
    pk_columns: list[str] = Field(default_factory=list)
    is_visible: bool = True
    tenant_filter_column: str | None = Field(default=None, max_length=128)


class TableUpdate(_Base):
    table_name: str | None = Field(default=None, min_length=1, max_length=128)
    business_name: str | None = Field(default=None, min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=2000)
    grain: str | None = Field(default=None, max_length=255)
    pk_columns: list[str] | None = None
    is_visible: bool | None = None
    tenant_filter_column: str | None = Field(default=None, max_length=128)


class TableRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    model_id: uuid.UUID
    table_name: str
    business_name: str
    comment: str | None
    grain: str | None
    pk_columns: list[str]
    is_visible: bool
    tenant_filter_column: str | None
    created_at: datetime
    updated_at: datetime


class ColumnCreate(_Base):
    column_name: str = Field(min_length=1, max_length=128)
    data_type: str = Field(min_length=1, max_length=64)
    business_name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    semantic_type: SemanticType = "text"
    is_filterable: bool = True
    pii_level: PiiLevel = "L0"
    mask_rule: str | None = Field(default=None, max_length=255)
    enum_values: list[Any] = Field(default_factory=list)
    synonyms: list[str] = Field(default_factory=list)


class ColumnUpdate(_Base):
    column_name: str | None = Field(default=None, min_length=1, max_length=128)
    data_type: str | None = Field(default=None, min_length=1, max_length=64)
    business_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    semantic_type: SemanticType | None = None
    is_filterable: bool | None = None
    pii_level: PiiLevel | None = None
    mask_rule: str | None = Field(default=None, max_length=255)
    enum_values: list[Any] | None = None
    synonyms: list[str] | None = None


class ColumnRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    table_id: uuid.UUID
    column_name: str
    data_type: str
    business_name: str
    description: str | None
    semantic_type: SemanticType
    is_filterable: bool
    pii_level: PiiLevel
    mask_rule: str | None
    enum_values: list[Any]
    synonyms: list[str]
    created_at: datetime
    updated_at: datetime


class MetricFormat(_Base):
    unit: str | None = Field(default=None, max_length=32)
    decimals: int | None = Field(default=None, ge=0, le=12)


class MetricDimensionInput(_Base):
    column_id: uuid.UUID
    is_default: bool = False


class MetricDimensionRead(BaseModel):
    column_id: uuid.UUID
    is_default: bool


class MetricCreate(_Base):
    code: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    expression_sql: str = Field(min_length=1, max_length=4000)
    aggregation: str | None = Field(default=None, max_length=32)
    time_column: str | None = Field(default=None, max_length=255)
    format: MetricFormat | None = None
    synonyms: list[str] = Field(default_factory=list)
    owner_id: uuid.UUID | None = None
    calibre_note: str | None = Field(default=None, max_length=4000)
    status: MetricStatus = "draft"
    version: int = Field(default=1, ge=1)
    parent_metric_id: uuid.UUID | None = None
    dimensions: list[MetricDimensionInput] = Field(default_factory=list)


class MetricUpdate(_Base):
    code: str | None = Field(default=None, min_length=1, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    expression_sql: str | None = Field(default=None, min_length=1, max_length=4000)
    aggregation: str | None = Field(default=None, max_length=32)
    time_column: str | None = Field(default=None, max_length=255)
    format: MetricFormat | None = None
    synonyms: list[str] | None = None
    owner_id: uuid.UUID | None = None
    calibre_note: str | None = Field(default=None, max_length=4000)
    status: MetricStatus | None = None
    version: int | None = Field(default=None, ge=1)
    parent_metric_id: uuid.UUID | None = None
    dimensions: list[MetricDimensionInput] | None = None


class MetricRead(BaseModel):
    id: uuid.UUID
    model_id: uuid.UUID | None
    code: str
    name: str
    expression_sql: str
    aggregation: str | None
    time_column: str | None
    format: MetricFormat | None
    synonyms: list[str]
    owner_id: uuid.UUID | None
    calibre_note: str | None
    status: MetricStatus
    version: int
    parent_metric_id: uuid.UUID | None
    dimensions: list[MetricDimensionRead]
    created_at: datetime
    updated_at: datetime


class SynonymCreate(_Base):
    term: str = Field(min_length=1, max_length=128)
    weight: float = Field(default=1.0, ge=0.0, le=100.0)


class SynonymUpdate(_Base):
    term: str | None = Field(default=None, min_length=1, max_length=128)
    weight: float | None = Field(default=None, ge=0.0, le=100.0)


class SynonymRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    target_type: TargetType
    target_id: uuid.UUID | None
    term: str
    weight: float
    created_at: datetime
    updated_at: datetime


class SemanticModelList(BaseModel):
    items: list[SemanticModelRead]
    total: int
    limit: int
    offset: int


class TableList(BaseModel):
    items: list[TableRead]
    total: int
    limit: int
    offset: int


class ColumnList(BaseModel):
    items: list[ColumnRead]
    total: int
    limit: int
    offset: int


class MetricList(BaseModel):
    items: list[MetricRead]
    total: int
    limit: int
    offset: int


class SynonymList(BaseModel):
    items: list[SynonymRead]
    total: int
    limit: int
    offset: int


class ValidationIssue(_Base):
    code: str
    path: str
    message: str
    severity: Literal["error", "warning"] = "error"


class ValidationResponse(BaseModel):
    errors: list[ValidationIssue]
    warnings: list[ValidationIssue]


class ImportRequest(_Base):
    """JSON transport for a YAML document or the three CSV files.

    The architecture sample files are unchanged: ``content`` carries a single
    YAML document, ``tables``/``columns``/``metrics`` carry the UTF-8 CSV bodies.
    """

    format: ImportFormat
    dry_run: bool = True
    content: str | None = Field(default=None, description="YAML document (format=yaml)")
    tables: str | None = Field(default=None, description="tables.csv body (format=csv)")
    columns: str | None = Field(default=None, description="columns.csv body (format=csv)")
    metrics: str | None = Field(default=None, description="metrics.csv body (format=csv)")


class ImportCreated(BaseModel):
    kind: Literal["model", "table", "column", "metric", "synonym"]
    key: str
    id: uuid.UUID | None = None


class ImportUpdated(BaseModel):
    kind: Literal["model", "table", "column", "metric", "synonym"]
    key: str
    id: uuid.UUID | None = None
    before: dict[str, Any]
    after: dict[str, Any]


class ImportResponse(BaseModel):
    dry_run: bool
    applied: bool
    created: list[ImportCreated] = Field(default_factory=list)
    updated: list[ImportUpdated] = Field(default_factory=list)
    unchanged: list[str] = Field(default_factory=list)
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)


class GraphTableRef(BaseModel):
    table_id: uuid.UUID
    table_name: str
    columns: list[uuid.UUID] = Field(default_factory=list)


class GraphMetric(BaseModel):
    metric_id: uuid.UUID
    code: str
    tables: list[GraphTableRef]
    expression_refs: list[str]
    lineage: list[dict[str, Any]]


class GraphResponse(BaseModel):
    model: SemanticModelRead
    metrics: list[GraphMetric]
    tables: list[TableRead]
    lineage: list[dict[str, Any]]
