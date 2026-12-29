"""Open the release datasource as a guarded SELECT executor."""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.errors import SqlExecutionError
from app.datasources.base import DatasourceAdapter, DatasourceTarget
from app.datasources.registry import create_adapter
from app.models.semantic import Datasource
from app.sqlguard.execute import SelectExecutor


class ExecutorProvider(Protocol):
    async def open(self, snapshot: dict[str, Any]) -> SelectExecutor: ...

    async def close(self, executor: SelectExecutor) -> None: ...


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
]
