"""Open the release datasource as a guarded SELECT executor."""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import DatasourceUnavailableError, SqlExecutionError
from app.datasources.availability import query_availability
from app.datasources.base import DatasourceAdapter, DatasourceTarget
from app.datasources.registry import create_adapter
from app.models.semantic import Datasource
from app.sqlguard.execute import SelectExecutor


class ExecutorProvider(Protocol):
    async def open(self, snapshot: dict[str, Any]) -> SelectExecutor: ...

    async def close(self, executor: SelectExecutor) -> None: ...


def _unavailable(datasource: Datasource, reason: str) -> DatasourceUnavailableError:
    return DatasourceUnavailableError(
        "Datasource is not available for queries",
        details={
            "reason": reason,
            "datasource_id": str(datasource.id),
            "dialect": datasource.dialect,
        },
    )


async def ensure_snapshot_queryable(session: AsyncSession, snapshot: dict[str, Any]) -> None:
    """Reject a turn before any work if the release datasource is unavailable.

    Turn creation and the executor provider both call this, so neither the HTTP
    entry point nor a directly constructed provider/request can reach a Doris
    adapter while the datasource is unverified.
    """
    try:
        chosen = _choose_datasource(snapshot)
    except SqlExecutionError:
        # No datasource in the snapshot: the generator decides what to do.
        return
    raw_id = chosen.get("id")
    if not raw_id:
        return
    try:
        datasource_id = uuid.UUID(str(raw_id))
    except (TypeError, ValueError):
        return
    row = await session.get(Datasource, datasource_id)
    if row is None:
        # Execution reports datasource_not_found with its own error.
        return
    available, reason = query_availability(row)
    if not available:
        raise _unavailable(row, reason or "datasource_unverified")


class DatasourceExecutorProvider:
    """Resolve the snapshot datasource row, then open a read-only adapter."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings

    async def open(self, snapshot: dict[str, Any]) -> SelectExecutor:
        datasource = _choose_datasource(snapshot)
        datasource_id = datasource.get("id")
        if not datasource_id:
            raise SqlExecutionError(
                "Active release has no datasource",
                details={"reason": "release_datasource_missing"},
            )
        async with self.session_factory() as session:
            row = await session.get(Datasource, uuid.UUID(str(datasource_id)))
            if row is None:
                raise SqlExecutionError(
                    "Release datasource is unavailable",
                    details={"reason": "datasource_not_found"},
                )
            # Last line of defence: even a caller that bypasses turn creation
            # cannot open an unverified/unhealthy datasource.
            available, reason = query_availability(row)
            if not available:
                raise _unavailable(row, reason or "datasource_unverified")
            target = DatasourceTarget(
                dialect=row.dialect,
                host=row.host,
                port=row.port,
                database_name=row.database_name,
                username=row.username,
                secret_ref=row.secret_ref,
                schema_name=row.schema_name,
            )
        adapter = create_adapter(target, self.settings)
        await adapter.connect()
        return adapter

    async def close(self, executor: SelectExecutor) -> None:
        if isinstance(executor, DatasourceAdapter):
            await executor.close()


def _choose_datasource(snapshot: dict[str, Any]) -> dict[str, Any]:
    datasources = snapshot.get("datasources") or []
    if not datasources:
        raise SqlExecutionError(
            "Active release has no datasource",
            details={"reason": "release_datasource_missing"},
        )
    wanted = next(
        (
            str(table.get("datasource_id"))
            for table in snapshot.get("tables") or []
            if table.get("datasource_id")
        ),
        None,
    )
    for item in datasources:
        if wanted is None or str(item.get("id")) == wanted:
            return dict(item)
    return dict(datasources[0])


def datasource_id_from_snapshot(snapshot: dict[str, Any]) -> uuid.UUID | None:
    """Best-effort datasource id for audit; invalid ids are simply omitted."""
    try:
        return uuid.UUID(str(_choose_datasource(snapshot).get("id")))
    except (ValueError, TypeError, SqlExecutionError):
        return None


__all__ = [
    "DatasourceExecutorProvider",
    "ExecutorProvider",
    "datasource_id_from_snapshot",
    "ensure_snapshot_queryable",
]
