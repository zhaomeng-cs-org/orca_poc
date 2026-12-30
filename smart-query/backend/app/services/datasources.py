"""Datasource registration and probe use-cases."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import (
    AppError,
    DatasourceConflictError,
    DatasourceTimeoutError,
    ErrorCode,
    NotFoundError,
)
from app.core.logging import get_logger
from app.datasources.availability import CONNECTION_FIELDS, config_fingerprint
from app.datasources.base import DatasourceTarget, ProbeResult
from app.datasources.registry import create_adapter
from app.models.semantic import Datasource, Release
from app.schemas.datasources import DatasourceTestRequest

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DatasourcePage:
    items: list[Datasource]
    total: int
    limit: int
    offset: int


def _target_of(datasource: Datasource) -> DatasourceTarget:
    return DatasourceTarget(
        dialect=datasource.dialect,
        host=datasource.host,
        port=datasource.port,
        database_name=datasource.database_name,
        schema_name=datasource.schema_name,
        username=datasource.username,
        secret_ref=datasource.secret_ref,
    )


def _target_of_request(payload: DatasourceTestRequest) -> DatasourceTarget:
    return DatasourceTarget(
        dialect=payload.dialect,
        host=payload.host,
        port=payload.port,
        database_name=payload.database_name,
        schema_name=payload.schema_name,
        username=payload.username,
        secret_ref=payload.secret_ref,
    )


async def list_datasources(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    dialect: str | None = None,
    status: str | None = None,
) -> DatasourcePage:
    conditions = [Datasource.tenant_id == tenant_id]
    if dialect is not None:
        conditions.append(Datasource.dialect == dialect)
    if status is not None:
        conditions.append(Datasource.status == status)

    total = await session.scalar(select(func.count()).select_from(Datasource).where(*conditions))
    rows = await session.scalars(
        select(Datasource)
        .where(*conditions)
        .order_by(Datasource.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return DatasourcePage(
        items=list(rows.all()),
        total=int(total or 0),
        limit=limit,
        offset=offset,
    )


async def get_datasource(
    session: AsyncSession, tenant_id: uuid.UUID, datasource_id: uuid.UUID
) -> Datasource:
    datasource = await session.scalar(
        select(Datasource).where(Datasource.tenant_id == tenant_id, Datasource.id == datasource_id)
    )
    if datasource is None:
        raise NotFoundError(
            "Datasource not found",
            code=ErrorCode.DATASOURCE_NOT_FOUND,
            details={"reason": "datasource_not_found"},
        )
    return datasource


async def create_datasource(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    fields: dict[str, Any],
) -> Datasource:
    datasource = Datasource(tenant_id=tenant_id, **fields)
    # Admission fingerprint: the coordinates as they were created. If a later
    # PATCH changes any of them, availability fails until a probe re-admits.
    datasource.config_fingerprint = config_fingerprint(datasource)
    session.add(datasource)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise DatasourceConflictError(
            "Datasource code already exists for this tenant",
            details={"reason": "duplicate_code"},
        ) from None
    await session.refresh(datasource)
    logger.info(
        "datasource_created",
        datasource_id=str(datasource.id),
        dialect=datasource.dialect,
    )
    return datasource


async def _referenced_by_release(session: AsyncSession, datasource: Datasource) -> bool:
    """True when any release snapshot (draft included) pins this datasource.

    Drafts count: a release's snapshot is fixed at creation, so letting a dialect
    change land under a draft means the published snapshot and the row disagree
    — the SQL guard would use one dialect and the adapter another.
    """
    count = await session.scalar(
        select(func.count())
        .select_from(Release)
        .where(
            Release.tenant_id == datasource.tenant_id,
            cast(Release.snapshot["datasources"], JSONB).contains([{"id": str(datasource.id)}]),
        )
    )
    return bool(count)


async def update_datasource(
    session: AsyncSession,
    datasource: Datasource,
    changes: dict[str, object],
) -> Datasource:
    changed_connection_fields = {
        field
        for field, value in changes.items()
        if field in CONNECTION_FIELDS and getattr(datasource, field) != value
    }
    if "dialect" in changed_connection_fields and await _referenced_by_release(session, datasource):
        # Immutable release snapshots store the dialect; changing it under them
        # would fork the guard's dialect from the adapter's.
        raise DatasourceConflictError(
            "Datasource dialect is fixed while a release snapshot references it",
            details={"reason": "datasource_referenced_by_release"},
        )
    if changed_connection_fields and datasource.config_fingerprint is None:
        # Backfill the admitted coordinates before overwriting them, so a row
        # created before this column existed is still invalidated by its first
        # connection-coordinate edit.
        datasource.config_fingerprint = config_fingerprint(datasource)
    for field, value in changes.items():
        setattr(datasource, field, value)
    if changed_connection_fields:
        # The previous probe/verification described a different target.
        datasource.status = "unknown"
        datasource.verification_status = "unverified"
        datasource.last_tested_at = None
        datasource.readonly_probe_json = None
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise DatasourceConflictError(
            "Datasource code already exists for this tenant",
            details={"reason": "duplicate_code"},
        ) from None
    await session.refresh(datasource)
    return datasource


async def delete_datasource(session: AsyncSession, datasource: Datasource) -> None:
    await session.delete(datasource)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise DatasourceConflictError(
            "Datasource is still referenced by a semantic model",
            details={"reason": "datasource_in_use"},
        ) from None


async def _probe(target: DatasourceTarget, settings: Settings) -> ProbeResult:
    adapter = create_adapter(target, settings)

    async def _connect_and_probe() -> ProbeResult:
        await adapter.connect()
        return await adapter.probe_readonly()

    try:
        return await asyncio.wait_for(
            _connect_and_probe(), timeout=settings.datasource_probe_timeout_seconds
        )
    except TimeoutError:
        raise DatasourceTimeoutError(
            details={"dialect": target.dialect, "reason": "probe_timeout"}
        ) from None
    finally:
        await adapter.close()


async def probe_datasource(datasource: Datasource, settings: Settings) -> ProbeResult:
    """Run a read-only probe without persisting status (publish gating)."""
    return await _probe(_target_of(datasource), settings)


async def test_datasource(
    session: AsyncSession,
    datasource: Datasource,
    settings: Settings,
) -> ProbeResult:
    """Probe a saved datasource, persisting status/last-tested and probe facts."""
    try:
        result = await _probe(_target_of(datasource), settings)
    except AppError as exc:
        datasource.status = "failed"
        datasource.last_tested_at = datetime.now(UTC)
        datasource.readonly_probe_json = {"error_code": str(exc.code)}
        await session.commit()
        logger.info(
            "datasource_probe_failed",
            datasource_id=str(datasource.id),
            dialect=datasource.dialect,
            error_code=str(exc.code),
        )
        raise

    datasource.status = "ok"
    datasource.last_tested_at = datetime.now(UTC)
    datasource.readonly_probe_json = result.probe.as_dict()
    # A successful probe is the re-admission point after a config change.
    datasource.config_fingerprint = config_fingerprint(datasource)
    await session.commit()
    logger.info(
        "datasource_probe_ok",
        datasource_id=str(datasource.id),
        dialect=datasource.dialect,
        latency_ms=result.latency_ms,
    )
    return result


async def test_unsaved_datasource(
    payload: DatasourceTestRequest,
    settings: Settings,
) -> ProbeResult:
    return await _probe(_target_of_request(payload), settings)
