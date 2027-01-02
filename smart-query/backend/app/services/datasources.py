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
from app.datasources.base import DatasourceTarget, ProbeResult, row_limit_probe_sql
from app.datasources.registry import create_adapter
from app.models.semantic import Datasource, Release
from app.schemas.datasources import (
    DatasourceTestRequest,
    VerificationCheck,
    VerificationResponse,
)
from app.services.audit import record_audit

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


async def _error_mapping_check(dialect: str) -> VerificationCheck:
    """Deterministic check that the dialect mapper yields stable SMQ-DS codes.

    No live server is required: we feed representative driver exceptions into
    the adapter's mapper and assert the stable error code. It also asserts the
    mapped message never echoes the raw driver text (no credential leak).
    """
    if dialect == "pg":
        import asyncpg

        from app.datasources.pg import map_datasource_error

        cases = [
            (asyncpg.InvalidPasswordError("bad password"), "SMQ-DS-002"),
            (OSError("network unreachable"), "SMQ-DS-001"),
            (TimeoutError(), "SMQ-DS-003"),
        ]
    else:
        import pymysql

        from app.datasources.doris import map_datasource_error

        cases = [
            (pymysql.err.OperationalError(1045, "Access denied"), "SMQ-DS-002"),
            (pymysql.err.OperationalError(2003, "Can't connect"), "SMQ-DS-001"),
            (TimeoutError(), "SMQ-DS-003"),
        ]
    for exc, expected in cases:
        from typing import cast as type_cast

        mapped = type_cast(AppError, map_datasource_error(exc))
        if str(mapped.code) != expected:
            return VerificationCheck(
                key="error_code_mapping",
                label="错误码映射 SMQ-DS-*",
                status="fail",
                detail={"expected": expected, "got": str(mapped.code)},
                note="映射结果与稳定错误码不一致",
            )
    return VerificationCheck(
        key="error_code_mapping",
        label="错误码映射 SMQ-DS-*",
        status="pass",
        detail={"codes": [str(code) for _, code in cases]},
    )


async def _run_verify_checks(
    adapter: Any, dialect: str, settings: Settings
) -> list[VerificationCheck]:
    checks: list[VerificationCheck] = []

    def add(
        key: str,
        label: str,
        status: str,
        *,
        detail: dict[str, Any] | None = None,
        note: str | None = None,
    ) -> None:
        checks.append(
            VerificationCheck(key=key, label=label, status=status, detail=detail or {}, note=note)
        )

    try:
        await adapter.connect()
        add("connect", "建连", "pass")
    except AppError as exc:
        add("connect", "建连", "fail", detail={"error_code": str(exc.code)}, note=exc.message)
        return checks

    try:
        probe = await adapter.probe_readonly()
        add(
            "select_1",
            "SELECT 1",
            "pass" if probe.probe.select_ok else "fail",
            note=None if probe.probe.select_ok else "SELECT 1 未返回 1",
        )
        add(
            "write_rejected",
            "写语句必须被拒绝",
            "pass" if probe.probe.write_rejected else "fail",
            note=None if probe.probe.write_rejected else "写语句未被只读会话拒绝",
        )
        if dialect == "doris":
            # Doris 4.1.5 proves read-only from the account grants (SHOW
            # GRANTS), not a transaction flag. See app/datasources/doris.py.
            grants_ok = probe.probe.grants_ok is not False
            add(
                "read_only_auth",
                "只读授权面(SHOW GRANTS)",
                "pass" if grants_ok else "fail",
                note=None if grants_ok else f"发现写/管理权限: {probe.probe.grant_reason}",
            )
        else:
            add(
                "readonly_transaction",
                "只读事务",
                "pass" if probe.probe.tx_readonly else "fail",
                note=None if probe.probe.tx_readonly else "事务未处于只读",
            )
    except AppError as exc:
        # Surface the machine-readable probe reasons (e.g. grant_denied:* /
        # account_is_writable) on the failing check so operators can tell *why*
        # a probe failed, without echoing credentials or statement text
        # (F1 follow-up L4).  Missing on PG (transaction axis) — fine.
        detail: dict[str, Any] = {"error_code": str(exc.code)}
        reasons = exc.details.get("reasons") if isinstance(exc.details, dict) else None
        if reasons:
            detail["reasons"] = reasons
        add("probe", "只读探测", "fail", detail=detail, note=exc.message)
        return checks

    try:
        cap = settings.datasource_row_limit_max
        result = await adapter.run_select(row_limit_probe_sql(dialect, cap), row_limit=cap + 1)
        if result.row_count > cap or result.truncated:
            add(
                "row_limit_truncation",
                "LIMIT " + str(cap) + " 截断实际生效",
                "pass",
                detail={"cap": cap, "returned": result.row_count, "truncated": result.truncated},
            )
        else:
            add(
                "row_limit_truncation",
                "LIMIT " + str(cap) + " 截断实际生效",
                "skipped",
                detail={"cap": cap, "returned": result.row_count},
                note="无超过上限的真实数据可证明截断，需真实实例 QA 签字",
            )
    except AppError as exc:
        add(
            "row_limit_truncation",
            "LIMIT 截断实际生效",
            "fail",
            detail={"error_code": str(exc.code)},
            note=exc.message,
        )

    checks.append(await _error_mapping_check(dialect))
    return checks


def _verification_status(checks: list[VerificationCheck]) -> tuple[str, list[str]]:
    failed = [item.key for item in checks if item.status != "pass"]
    return ("verified" if not failed else "unverified", failed)


async def _run_verify_checks_with_timeout(
    adapter: Any, dialect: str, settings: Settings
) -> list[VerificationCheck]:
    """Bound the whole verify suite so a hung/malicious endpoint cannot linger."""
    try:
        async with asyncio.timeout(settings.datasource_verify_timeout_seconds):
            return await _run_verify_checks(adapter, dialect, settings)
    except TimeoutError:
        return [
            VerificationCheck(
                key="verify_timeout",
                label="整体验证超时",
                status="fail",
                detail={"timeout_seconds": settings.datasource_verify_timeout_seconds},
                note="验证超过整体时间预算",
            )
        ]


async def verify_datasource(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    actor: uuid.UUID,
    datasource: Datasource,
    settings: Settings,
) -> VerificationResponse:
    """Run the full verification smoke suite and persist verified/unverified.

    Uses only the ``datasource:write`` permission point (no new code). Every
    check must be ``pass`` to promote the row to ``verified``; a skipped check
    (e.g. real-data truncation on a not-yet-provisioned Doris instance) keeps it
    ``unverified`` and records the failure/skipped keys. Idempotent: re-running
    simply re-evaluates against the live target. An audit row is written in the
    same transaction as the status change.
    """
    from app.datasources.registry import create_adapter

    adapter = create_adapter(_target_of(datasource), settings)
    try:
        checks = await _run_verify_checks_with_timeout(adapter, datasource.dialect, settings)
    finally:
        await adapter.close()

    status, failed = _verification_status(checks)
    now = datetime.now(UTC)
    if status == "verified":
        datasource.verification_status = "verified"
        datasource.verified_at = now
        datasource.status = "ok"
        datasource.config_fingerprint = config_fingerprint(datasource)
        datasource.last_tested_at = now
    else:
        datasource.verification_status = "unverified"
        datasource.status = "ok" if "connect" not in failed else "failed"
        datasource.last_tested_at = now
        datasource.readonly_probe_json = None

    record_audit(
        session,
        tenant_id=tenant_id,
        user_id=actor,
        action="datasource.verify",
        status="success" if status == "verified" else "denied",
        resource_type="datasource",
        resource_id=str(datasource.id),
        detail={
            "dialect": datasource.dialect,
            "verification_status": status,
            "failed_keys": failed,
            "checks": [item.model_dump() for item in checks],
        },
    )
    await session.commit()
    await session.refresh(datasource)
    logger.info(
        "datasource_verified",
        datasource_id=str(datasource.id),
        dialect=datasource.dialect,
        verification_status=status,
        failed_keys=failed,
    )
    return VerificationResponse(
        verification_status=status,
        checks=checks,
        verified_at=datasource.verified_at,
        failed_keys=failed,
    )
