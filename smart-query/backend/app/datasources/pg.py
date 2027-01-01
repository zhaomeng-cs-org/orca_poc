"""PostgreSQL datasource adapter (asyncpg, read-only sessions)."""

from __future__ import annotations

import asyncio
from time import perf_counter
from typing import Any

import asyncpg
from asyncpg.exceptions import (
    InsufficientPrivilegeError,
    InvalidAuthorizationSpecificationError,
    InvalidPasswordError,
    PostgresError,
    ReadOnlySQLTransactionError,
)

from app.core.config import Settings
from app.core.errors import (
    DatasourceAuthError,
    DatasourceConnectionError,
    DatasourceProbeError,
    DatasourceTimeoutError,
)
from app.datasources.base import (
    DatasourceAdapter,
    DatasourceTarget,
    ProbeResult,
    ReadonlyProbe,
    ResolvedSecret,
    SelectResult,
    clamp_row_limit,
)

PROBE_WRITE_SQL = "CREATE TEMP TABLE smq_probe_noop (id integer)"


def _translate(exc: BaseException) -> Exception:
    """Map driver failures to stable SMQ-DS error codes (never echo credentials)."""
    if isinstance(exc, (InvalidPasswordError, InvalidAuthorizationSpecificationError)):
        return DatasourceAuthError(details={"dialect": "pg", "reason": "authentication"})
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return DatasourceTimeoutError(details={"dialect": "pg", "reason": "timeout"})
    if isinstance(exc, OSError):
        return DatasourceConnectionError(details={"dialect": "pg", "reason": "network"})
    if isinstance(exc, PostgresError):
        return DatasourceConnectionError(
            details={"dialect": "pg", "sqlstate": exc.sqlstate or "unknown"}
        )
    return DatasourceConnectionError(details={"dialect": "pg", "reason": "unknown"})


class PgAdapter(DatasourceAdapter):
    def __init__(self, target: DatasourceTarget, secret: ResolvedSecret, settings: Settings):
        super().__init__(target, secret, settings)
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        if self._pool is not None:
            return
        username = self._secret.username or self.target.username
        server_settings: dict[str, str] = {
            "application_name": "smq-datasource",
            "default_transaction_read_only": "on",
            "statement_timeout": str(self.settings.datasource_statement_timeout_ms),
        }
        if self.target.schema_name:
            server_settings["search_path"] = self.target.schema_name
        try:
            self._pool = await asyncpg.create_pool(
                host=self.target.host,
                port=self.target.port,
                user=username,
                password=self._secret.password,
                database=self.target.database_name,
                min_size=self.settings.datasource_pool_min_size,
                max_size=self.settings.datasource_pool_max_size,
                timeout=self.settings.datasource_connect_timeout_seconds,
                command_timeout=self.settings.datasource_command_timeout_seconds,
                server_settings=server_settings,
            )
        except (PostgresError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

    def _require_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise DatasourceConnectionError(details={"dialect": "pg", "reason": "not_connected"})
        return self._pool

    async def ping(self) -> float:
        pool = self._require_pool()
        started = perf_counter()
        try:
            async with pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
        except (PostgresError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None
        return round((perf_counter() - started) * 1000, 2)

    async def server_version(self) -> str:
        pool = self._require_pool()
        try:
            async with pool.acquire() as conn:
                version = await conn.fetchval("SELECT version()")
        except (PostgresError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None
        return str(version)

    async def probe_readonly(self) -> ProbeResult:
        pool = self._require_pool()
        started = perf_counter()
        try:
            async with pool.acquire() as conn:
                tx = conn.transaction(readonly=True)
                await tx.start()
                try:
                    select_ok = await conn.fetchval("SELECT 1") == 1
                    read_only_setting = await conn.fetchval("SHOW transaction_read_only")
                    tx_readonly = str(read_only_setting).lower() == "on"

                    write_rejected = False
                    try:
                        await conn.execute(PROBE_WRITE_SQL)
                    except ReadOnlySQLTransactionError:
                        write_rejected = True
                    except InsufficientPrivilegeError:
                        # A restricted role may reject CREATE before the read-only
                        # check fires; that still proves the write cannot land.
                        write_rejected = True
                finally:
                    # Always roll back: even a surprising success leaves no object.
                    await tx.rollback()
                version = await conn.fetchval("SELECT version()")
        except (PostgresError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

        probe = ReadonlyProbe(
            select_ok=select_ok,
            write_rejected=write_rejected,
            tx_readonly=tx_readonly,
        )
        if not probe.ok:
            raise DatasourceProbeError(
                "Read-only probe did not observe the expected guarantees",
                details={"dialect": "pg", "probe": probe.as_dict()},
            )
        return ProbeResult(
            ok=True,
            latency_ms=round((perf_counter() - started) * 1000, 2),
            server_version=str(version),
            probe=probe,
        )

    async def run_select(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        row_limit: int | None = None,
    ) -> SelectResult:
        pool = self._require_pool()
        limit = clamp_row_limit(self.settings, row_limit)
        rows: list[dict[str, Any]] = []
        columns: list[str] = []
        try:
            async with pool.acquire() as conn:
                tx = conn.transaction(readonly=True)
                await tx.start()
                try:
                    async for record in conn.cursor(sql, *params):
                        if not columns:
                            columns = list(record.keys())
                        rows.append(dict(record))
                        if len(rows) > limit:
                            break
                finally:
                    await tx.rollback()
        except (PostgresError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

        truncated = len(rows) > limit
        return SelectResult(columns=columns, rows=rows[:limit], truncated=truncated)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None


# Public mapping helper used by the verification smoke checks.
map_datasource_error = _translate
