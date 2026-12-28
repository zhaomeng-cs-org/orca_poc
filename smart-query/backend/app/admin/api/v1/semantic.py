"""Semantic models, tables, columns, metrics, synonyms, import and graph."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile

from app.core.db import get_session
from app.core.errors import (
    ForbiddenError,
    PayloadTooLargeError,
    SemanticImportError,
    UnsupportedMediaTypeError,
)
from app.core.rbac import Principal, get_current_principal, require_permission
from app.schemas.common import ERROR_RESPONSES
from app.schemas.semantic import (
    ColumnCreate,
    ColumnList,
    ColumnRead,
    ColumnUpdate,
    GraphResponse,
    ImportRequest,
    ImportResponse,
    MetricCreate,
    MetricList,
    MetricRead,
    MetricUpdate,
    SemanticModelCreate,
    SemanticModelList,
    SemanticModelRead,
    SemanticModelUpdate,
    SynonymCreate,
    SynonymList,
    SynonymRead,
    SynonymUpdate,
    TableCreate,
    TableList,
    TableRead,
    TableUpdate,
    TargetType,
    ValidationResponse,
)
from app.services import semantic as service
from app.services.import_gate import ImportGate
from app.services.semantic_import import (
    COLUMN_HEADERS,
    METRIC_HEADERS,
    TABLE_HEADERS,
    import_semantic,
)

router = APIRouter(tags=["semantic"])

MAX_IMPORT_BYTES = 5 * 1024 * 1024
_IMPORT_SUFFIXES = {".yaml", ".yml", ".csv"}
# Part Content-Type is checked against the filename suffix before parsing.
# Generic/binary types carry no format claim and defer to the suffix; anything
# that names a concrete format must agree with the suffix family.
_GENERIC_PART_TYPES = frozenset({"", "application/octet-stream", "binary/octet-stream"})
_PART_TYPE_FAMILIES = {
    "yaml": frozenset(
        {
            "application/yaml",
            "text/yaml",
            "application/x-yaml",
            "text/x-yaml",
            "application/vnd.yaml",
        }
    ),
    "csv": frozenset({"text/csv", "application/csv", "text/plain", "application/vnd.ms-excel"}),
}
_CSV_HEADERS = {
    TABLE_HEADERS: "tables",
    COLUMN_HEADERS: "columns",
    METRIC_HEADERS: "metrics",
}
_EMPTY_CSV = {
    "tables": ",".join(TABLE_HEADERS),
    "columns": ",".join(COLUMN_HEADERS),
    "metrics": ",".join(METRIC_HEADERS),
}

SemanticRead = Annotated[Principal, Depends(require_permission("semantic:read"))]
SemanticWrite = Annotated[Principal, Depends(require_permission("semantic:write"))]
MetricReadPrincipal = Annotated[Principal, Depends(require_permission("metric:read"))]
MetricWrite = Annotated[Principal, Depends(require_permission("metric:write"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _require(principal: Principal, permission: str) -> None:
    if not principal.has_permission(permission):
        raise ForbiddenError("Permission denied", details={"required_permission": permission})


def _model_list(page: service.Page) -> SemanticModelList:
    return SemanticModelList(
        items=[SemanticModelRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


def _table_list(page: service.Page) -> TableList:
    return TableList(
        items=[TableRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


def _column_list(page: service.Page) -> ColumnList:
    return ColumnList(
        items=[ColumnRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


def _synonym_list(page: service.Page) -> SynonymList:
    return SynonymList(
        items=[SynonymRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


# --------------------------------------------------------------------------
# models
# --------------------------------------------------------------------------
@router.get("/semantic-models", response_model=SemanticModelList, responses=ERROR_RESPONSES)
async def list_models(
    principal: SemanticRead,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    name: str | None = None,
) -> SemanticModelList:
    page = await service.list_models(
        session, principal.tenant_id, limit=limit, offset=offset, name=name
    )
    return _model_list(page)


@router.post(
    "/semantic-models",
    response_model=SemanticModelRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_model(
    payload: SemanticModelCreate,
    principal: SemanticWrite,
    session: SessionDep,
) -> SemanticModelRead:
    if payload.status != "draft":
        _require(principal, "semantic:publish")
    model = await service.create_model(session, principal.tenant_id, payload)
    return SemanticModelRead.model_validate(model)


@router.get(
    "/semantic-models/{model_id}", response_model=SemanticModelRead, responses=ERROR_RESPONSES
)
async def get_model(
    model_id: uuid.UUID, principal: SemanticRead, session: SessionDep
) -> SemanticModelRead:
    model = await service.get_model(session, principal.tenant_id, model_id)
    return SemanticModelRead.model_validate(model)


@router.patch(
    "/semantic-models/{model_id}", response_model=SemanticModelRead, responses=ERROR_RESPONSES
)
async def update_model(
    model_id: uuid.UUID,
    payload: SemanticModelUpdate,
    principal: SemanticWrite,
    session: SessionDep,
) -> SemanticModelRead:
    if payload.status in {"active", "archived"}:
        _require(principal, "semantic:publish")
    model = await service.get_model(session, principal.tenant_id, model_id)
    model = await service.update_model(session, model, payload)
    return SemanticModelRead.model_validate(model)


@router.delete(
    "/semantic-models/{model_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERROR_RESPONSES,
)
async def delete_model(
    model_id: uuid.UUID, principal: SemanticWrite, session: SessionDep
) -> Response:
    model = await service.get_model(session, principal.tenant_id, model_id)
    await service.delete_model(session, model)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------
# tables
# --------------------------------------------------------------------------
@router.get(
    "/semantic-models/{model_id}/tables", response_model=TableList, responses=ERROR_RESPONSES
)
async def list_tables(
    model_id: uuid.UUID,
    principal: SemanticRead,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    name: str | None = None,
) -> TableList:
    model = await service.get_model(session, principal.tenant_id, model_id)
    page = await service.list_tables(session, model, limit=limit, offset=offset, name=name)
    return _table_list(page)


@router.post(
    "/semantic-models/{model_id}/tables",
    response_model=TableRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_table(
    model_id: uuid.UUID,
    payload: TableCreate,
    principal: SemanticWrite,
    session: SessionDep,
) -> TableRead:
    model = await service.get_model(session, principal.tenant_id, model_id)
    table = await service.create_table(session, model, payload)
    return TableRead.model_validate(table)


@router.get("/tables/{table_id}", response_model=TableRead, responses=ERROR_RESPONSES)
async def get_table(table_id: uuid.UUID, principal: SemanticRead, session: SessionDep) -> TableRead:
    table = await service.get_table(session, principal.tenant_id, table_id)
    return TableRead.model_validate(table)


@router.patch("/tables/{table_id}", response_model=TableRead, responses=ERROR_RESPONSES)
async def update_table(
    table_id: uuid.UUID,
    payload: TableUpdate,
    principal: SemanticWrite,
    session: SessionDep,
) -> TableRead:
    table = await service.get_table(session, principal.tenant_id, table_id)
    table = await service.update_table(session, table, payload)
    return TableRead.model_validate(table)


@router.delete(
    "/tables/{table_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERROR_RESPONSES,
)
async def delete_table(
    table_id: uuid.UUID, principal: SemanticWrite, session: SessionDep
) -> Response:
    table = await service.get_table(session, principal.tenant_id, table_id)
    await service.delete_table(session, table)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------
# columns
# --------------------------------------------------------------------------
@router.get("/tables/{table_id}/columns", response_model=ColumnList, responses=ERROR_RESPONSES)
async def list_columns(
    table_id: uuid.UUID,
    principal: SemanticRead,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    name: str | None = None,
) -> ColumnList:
    table = await service.get_table(session, principal.tenant_id, table_id)
    page = await service.list_columns(session, table, limit=limit, offset=offset, name=name)
    return _column_list(page)


@router.post(
    "/tables/{table_id}/columns",
    response_model=ColumnRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_column(
    table_id: uuid.UUID,
    payload: ColumnCreate,
    principal: SemanticWrite,
    session: SessionDep,
) -> ColumnRead:
    table = await service.get_table(session, principal.tenant_id, table_id)
    column = await service.create_column(session, table, payload)
    return ColumnRead.model_validate(column)


@router.get("/columns/{column_id}", response_model=ColumnRead, responses=ERROR_RESPONSES)
async def get_column(
    column_id: uuid.UUID, principal: SemanticRead, session: SessionDep
) -> ColumnRead:
    column = await service.get_column(session, principal.tenant_id, column_id)
    return ColumnRead.model_validate(column)


@router.patch("/columns/{column_id}", response_model=ColumnRead, responses=ERROR_RESPONSES)
async def update_column(
    column_id: uuid.UUID,
    payload: ColumnUpdate,
    principal: SemanticWrite,
    session: SessionDep,
) -> ColumnRead:
    column = await service.get_column(session, principal.tenant_id, column_id)
    column = await service.update_column(session, column, payload)
    return ColumnRead.model_validate(column)


@router.delete(
    "/columns/{column_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERROR_RESPONSES,
)
async def delete_column(
    column_id: uuid.UUID, principal: SemanticWrite, session: SessionDep
) -> Response:
    column = await service.get_column(session, principal.tenant_id, column_id)
    await service.delete_column(session, column)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------
# metrics
# --------------------------------------------------------------------------
@router.get(
    "/semantic-models/{model_id}/metrics", response_model=MetricList, responses=ERROR_RESPONSES
)
async def list_metrics(
    model_id: uuid.UUID,
    principal: MetricReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    code: str | None = None,
) -> MetricList:
    model = await service.get_model(session, principal.tenant_id, model_id)
    page = await service.list_metrics(session, model, limit=limit, offset=offset, code=code)
    return MetricList(
        items=list(page.items), total=page.total, limit=page.limit, offset=page.offset
    )


@router.post(
    "/semantic-models/{model_id}/metrics",
    response_model=MetricRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_metric(
    model_id: uuid.UUID,
    payload: MetricCreate,
    principal: MetricWrite,
    session: SessionDep,
) -> MetricRead:
    if payload.status != "draft":
        _require(principal, "metric:approve")
    model = await service.get_model(session, principal.tenant_id, model_id)
    return await service.create_metric(session, model, payload)


@router.get("/metrics/{metric_id}", response_model=MetricRead, responses=ERROR_RESPONSES)
async def get_metric(
    metric_id: uuid.UUID, principal: MetricReadPrincipal, session: SessionDep
) -> MetricRead:
    metric = await service.get_metric(session, principal.tenant_id, metric_id)
    return service.metric_read(
        metric,
        await service.dimensions_of(session, metric.id),
    )


@router.patch("/metrics/{metric_id}", response_model=MetricRead, responses=ERROR_RESPONSES)
async def update_metric(
    metric_id: uuid.UUID,
    payload: MetricUpdate,
    principal: MetricWrite,
    session: SessionDep,
) -> MetricRead:
    if payload.status in {"approved", "deprecated"}:
        _require(principal, "metric:approve")
    metric = await service.get_metric(session, principal.tenant_id, metric_id)
    return await service.update_metric(session, metric, payload)


@router.delete(
    "/metrics/{metric_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERROR_RESPONSES,
)
async def delete_metric(
    metric_id: uuid.UUID, principal: MetricWrite, session: SessionDep
) -> Response:
    metric = await service.get_metric(session, principal.tenant_id, metric_id)
    await service.delete_metric(session, metric)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------
# synonyms (target subresource)
# --------------------------------------------------------------------------
async def _get_target(
    session: AsyncSession, principal: Principal, target_type: TargetType, target_id: uuid.UUID
) -> None:
    if target_type == "table":
        await service.get_table(session, principal.tenant_id, target_id)
    elif target_type == "column":
        await service.get_column(session, principal.tenant_id, target_id)
    else:
        await service.get_metric(session, principal.tenant_id, target_id)


def _synonym_permission(target_type: TargetType, action: str) -> str:
    return f"{'metric' if target_type == 'metric' else 'semantic'}:{action}"


@router.get(
    "/{target_type}s/{target_id}/synonyms",
    response_model=SynonymList,
    responses=ERROR_RESPONSES,
)
async def list_synonyms(
    target_type: TargetType,
    target_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    term: str | None = None,
) -> SynonymList:
    _require(principal, _synonym_permission(target_type, "read"))
    await _get_target(session, principal, target_type, target_id)
    page = await service.list_synonyms(
        session,
        principal.tenant_id,
        target_type,
        target_id,
        limit=limit,
        offset=offset,
        term=term,
    )
    return _synonym_list(page)


@router.post(
    "/{target_type}s/{target_id}/synonyms",
    response_model=SynonymRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_synonym(
    target_type: TargetType,
    target_id: uuid.UUID,
    payload: SynonymCreate,
    principal: Annotated[Principal, Depends(get_current_principal)],
    session: SessionDep,
) -> SynonymRead:
    _require(principal, _synonym_permission(target_type, "write"))
    await _get_target(session, principal, target_type, target_id)
    synonym = await service.create_synonym(
        session,
        principal.tenant_id,
        target_type,
        target_id,
        term=payload.term,
        weight=payload.weight,
    )
    return SynonymRead.model_validate(synonym)


@router.patch(
    "/{target_type}s/{target_id}/synonyms/{synonym_id}",
    response_model=SynonymRead,
    responses=ERROR_RESPONSES,
)
async def update_synonym(
    target_type: TargetType,
    target_id: uuid.UUID,
    synonym_id: uuid.UUID,
    payload: SynonymUpdate,
    principal: Annotated[Principal, Depends(get_current_principal)],
    session: SessionDep,
) -> SynonymRead:
    _require(principal, _synonym_permission(target_type, "write"))
    await _get_target(session, principal, target_type, target_id)
    synonym = await service.get_synonym(
        session, principal.tenant_id, target_type, target_id, synonym_id
    )
    synonym = await service.update_synonym(
        session, synonym, term=payload.term, weight=payload.weight
    )
    return SynonymRead.model_validate(synonym)


@router.delete(
    "/{target_type}s/{target_id}/synonyms/{synonym_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERROR_RESPONSES,
)
async def delete_synonym(
    target_type: TargetType,
    target_id: uuid.UUID,
    synonym_id: uuid.UUID,
    principal: Annotated[Principal, Depends(get_current_principal)],
    session: SessionDep,
) -> Response:
    _require(principal, _synonym_permission(target_type, "write"))
    await _get_target(session, principal, target_type, target_id)
    synonym = await service.get_synonym(
        session, principal.tenant_id, target_type, target_id, synonym_id
    )
    await service.delete_synonym(session, synonym)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------
# import / validate / graph
# --------------------------------------------------------------------------
def _suffix_of(upload: UploadFile) -> str:
    return Path(upload.filename or "").suffix.lower()


def _check_part_content_type(upload: UploadFile, suffix: str, label: str) -> None:
    """Reject a part whose declared Content-Type disagrees with its suffix.

    A generic/absent type defers to the filename; a concrete type must belong
    to the suffix family (yaml maps to application/yaml etc., csv to text/csv
    or text/plain). Conflict is a 415, never a silent suffix-only fallback.
    """
    declared = (upload.content_type or "").split(";")[0].strip().lower()
    if declared in _GENERIC_PART_TYPES:
        return
    family = "yaml" if suffix in {".yaml", ".yml"} else "csv"
    if declared in _PART_TYPE_FAMILIES[family]:
        return
    raise UnsupportedMediaTypeError(
        "File extension and part Content-Type disagree",
        details={
            "errors": [
                {
                    "code": "content_type_mismatch",
                    "path": upload.filename or label,
                    "message": (
                        f"{suffix} does not accept part Content-Type {declared!r}; "
                        f"expected one of {sorted(_PART_TYPE_FAMILIES[family])}"
                    ),
                    "severity": "error",
                }
            ]
        },
    )


def _form_bool(value: Any) -> bool:
    if value is None or value == "":
        return True
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes"}:
            return True
        if text in {"false", "0", "no"}:
            return False
    raise SemanticImportError(
        "dry_run must be a boolean",
        details={
            "errors": [
                {
                    "code": "invalid_boolean",
                    "path": "dry_run",
                    "message": f"{value!r} is not a boolean",
                    "severity": "error",
                }
            ]
        },
    )


async def _read_upload(upload: UploadFile) -> str:
    # Reject from the reported size before touching the body; otherwise stop
    # after limit+1 bytes instead of buffering an arbitrarily large upload.
    if upload.size is not None and upload.size > MAX_IMPORT_BYTES:
        raise PayloadTooLargeError(
            f"Import file exceeds {MAX_IMPORT_BYTES} bytes",
            details={"max_bytes": MAX_IMPORT_BYTES, "size": upload.size},
        )
    chunks = bytearray()
    while True:
        chunk = await upload.read(64 * 1024)
        if not chunk:
            break
        chunks.extend(chunk)
        if len(chunks) > MAX_IMPORT_BYTES:
            raise PayloadTooLargeError(
                f"Import file exceeds {MAX_IMPORT_BYTES} bytes",
                details={"max_bytes": MAX_IMPORT_BYTES},
            )
    try:
        return bytes(chunks).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SemanticImportError(
            "Import file must be UTF-8",
            details={
                "errors": [
                    {
                        "code": "invalid_encoding",
                        "path": upload.filename or "file",
                        "message": "file is not valid UTF-8",
                        "severity": "error",
                    }
                ]
            },
        ) from None


def _csv_kind(content: str) -> str:
    first_line = content.splitlines()[0] if content.splitlines() else ""
    headers = tuple(part.strip() for part in first_line.split(","))
    kind = _CSV_HEADERS.get(headers)
    if kind is None:
        raise SemanticImportError(
            "CSV file headers are not recognised",
            details={
                "errors": [
                    {
                        "code": "invalid_headers",
                        "path": "file",
                        "message": "expected tables.csv, columns.csv or metrics.csv headers",
                        "severity": "error",
                    }
                ]
            },
        )
    return kind


async def _multipart_payload(request: Request) -> ImportRequest:
    form = await request.form()
    dry_run = _form_bool(form.get("dry_run"))
    file = form.get("file")
    named: dict[str, UploadFile] = {}
    for field in ("tables", "columns", "metrics"):
        part = form.get(field)
        if isinstance(part, UploadFile):
            named[field] = part

    if file is not None and not isinstance(file, UploadFile):
        file = None
    if file is None and not named:
        raise SemanticImportError(
            "Import file is required",
            details={
                "errors": [
                    {
                        "code": "missing_file",
                        "path": "file",
                        "message": "a .yaml/.yml/.csv file is required",
                        "severity": "error",
                    }
                ]
            },
        )

    if isinstance(file, UploadFile):
        suffix = _suffix_of(file)
        if suffix not in _IMPORT_SUFFIXES:
            raise SemanticImportError(
                "Unsupported import file extension",
                details={
                    "errors": [
                        {
                            "code": "unsupported_file_type",
                            "path": file.filename or "file",
                            "message": "only .yaml, .yml and .csv are accepted",
                            "severity": "error",
                        }
                    ]
                },
            )
        _check_part_content_type(file, suffix, "file")
        text = await _read_upload(file)
        if suffix in {".yaml", ".yml"}:
            if named:
                raise SemanticImportError(
                    "YAML import does not accept CSV parts",
                    details={
                        "errors": [
                            {
                                "code": "mixed_import",
                                "path": file.filename or "file",
                                "message": "upload either one YAML file or CSV parts",
                                "severity": "error",
                            }
                        ]
                    },
                )
            return ImportRequest(format="yaml", content=text, dry_run=dry_run)
        parts = {_csv_kind(text): text}
    else:
        parts = {}

    for field, upload in named.items():
        if _suffix_of(upload) != ".csv":
            raise SemanticImportError(
                "Unsupported CSV part extension",
                details={
                    "errors": [
                        {
                            "code": "unsupported_file_type",
                            "path": upload.filename or field,
                            "message": f"{field} must be a .csv file",
                            "severity": "error",
                        }
                    ]
                },
            )
        _check_part_content_type(upload, ".csv", field)
        parts[field] = await _read_upload(upload)

    return ImportRequest(
        format="csv",
        dry_run=dry_run,
        tables=parts.get("tables", _EMPTY_CSV["tables"]),
        columns=parts.get("columns", _EMPTY_CSV["columns"]),
        metrics=parts.get("metrics", _EMPTY_CSV["metrics"]),
    )


async def _read_limited_body(request: Request) -> bytes:
    """Read the JSON body with the import cap enforced *before* buffering.

    A declared Content-Length over the cap is rejected without reading the
    body; the stream is then counted as it arrives, because Content-Length can
    be forged or omitted. Nothing is buffered without a size check.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > MAX_IMPORT_BYTES:
                raise PayloadTooLargeError(
                    f"Import body exceeds {MAX_IMPORT_BYTES} bytes",
                    details={"max_bytes": MAX_IMPORT_BYTES, "size": int(declared)},
                )
        except ValueError:
            pass
    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > MAX_IMPORT_BYTES:
            raise PayloadTooLargeError(
                f"Import body exceeds {MAX_IMPORT_BYTES} bytes",
                details={"max_bytes": MAX_IMPORT_BYTES},
            )
    return bytes(chunks)


async def _import_payload(request: Request) -> ImportRequest:
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type == "application/json":
        try:
            return ImportRequest.model_validate_json(await _read_limited_body(request))
        except ValidationError as exc:
            raise RequestValidationError(exc.errors()) from None
    if media_type == "multipart/form-data":
        return await _multipart_payload(request)
    raise UnsupportedMediaTypeError(
        details={"supported": ["application/json", "multipart/form-data"]}
    )


@router.post(
    "/semantic-models/{model_id}/import",
    response_model=ImportResponse,
    responses=ERROR_RESPONSES,
)
async def import_model(
    model_id: uuid.UUID,
    request: Request,
    principal: SemanticWrite,
    session: SessionDep,
) -> ImportResponse:
    payload = await _import_payload(request)
    gate = ImportGate(request.app.state.redis, request.app.state.settings)
    async with gate.hold(principal.tenant_id, model_id):
        model = await service.get_model(session, principal.tenant_id, model_id)
        return await import_semantic(session, principal.tenant_id, model, payload)


@router.post(
    "/semantic-models/{model_id}/validate",
    response_model=ValidationResponse,
    responses=ERROR_RESPONSES,
)
async def validate_model(
    model_id: uuid.UUID, principal: SemanticRead, session: SessionDep
) -> ValidationResponse:
    await service.get_model(session, principal.tenant_id, model_id)
    errors, warnings = await service.validate_model(session, principal.tenant_id, model_id)
    return ValidationResponse(errors=errors, warnings=warnings)


@router.get(
    "/semantic-models/{model_id}/graph",
    response_model=GraphResponse,
    responses=ERROR_RESPONSES,
)
async def model_graph(
    model_id: uuid.UUID, principal: SemanticRead, session: SessionDep
) -> GraphResponse:
    return await service.model_graph(session, principal.tenant_id, model_id)
