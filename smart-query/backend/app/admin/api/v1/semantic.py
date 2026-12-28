"""Semantic models, tables, columns, metrics, synonyms, import and graph."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import ForbiddenError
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
from app.services.semantic_import import import_semantic

router = APIRouter(tags=["semantic"])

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
@router.post(
    "/semantic-models/{model_id}/import",
    response_model=ImportResponse,
    responses=ERROR_RESPONSES,
)
async def import_model(
    model_id: uuid.UUID,
    payload: ImportRequest,
    principal: SemanticWrite,
    session: SessionDep,
) -> ImportResponse:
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
