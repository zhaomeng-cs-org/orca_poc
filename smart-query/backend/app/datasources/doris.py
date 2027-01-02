"""Doris datasource adapter over the MySQL protocol (aiomysql).

Doris is not available in the local verification environment; this module is
covered by unit tests that mock the aiomysql pool/cursor boundary and assert
the SQL sent and the error mapping. It deliberately shares no SQL-dialect path
with the PostgreSQL adapter (sqlglot-based guards belong to M2).
"""

from __future__ import annotations

import asyncio
from time import perf_counter
from typing import Any

import aiomysql
import pymysql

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

SET_READONLY_SESSION = "SET SESSION TRANSACTION READ ONLY"
START_READONLY_TX = "START TRANSACTION READ ONLY"
PROBE_WRITE_SQL = "CREATE TEMP TABLE smq_probe_noop (id INT)"
AUTH_ERROR_CODES = frozenset({1044, 1045})
CONNECTION_ERROR_CODES = frozenset({2002, 2003, 2013, 2055})
READ_ONLY_ERROR_CODE = 1792


def _is_readonly_rejection(exc: BaseException) -> bool:
    if (
        isinstance(exc, pymysql.err.OperationalError)
        and exc.args
        and exc.args[0] == READ_ONLY_ERROR_CODE
    ):
        return True
    return "read only" in str(exc).lower()


def _translate(exc: BaseException) -> Exception:
    """Map MySQL/Doris failures to stable SMQ-DS error codes."""
    if isinstance(exc, pymysql.err.OperationalError) and exc.args:
        code = exc.args[0]
        if code in AUTH_ERROR_CODES:
            return DatasourceAuthError(details={"dialect": "doris", "reason": "authentication"})
        if code in CONNECTION_ERROR_CODES:
            return DatasourceConnectionError(details={"dialect": "doris", "reason": "network"})
        return DatasourceConnectionError(details={"dialect": "doris", "mysql_code": code})
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return DatasourceTimeoutError(details={"dialect": "doris", "reason": "timeout"})
    if isinstance(exc, (OSError, pymysql.err.MySQLError)):
        return DatasourceConnectionError(details={"dialect": "doris", "reason": "network"})
    return DatasourceConnectionError(details={"dialect": "doris", "reason": "unknown"})


class DorisAdapter(DatasourceAdapter):
    def __init__(self, target: DatasourceTarget, secret: ResolvedSecret, settings: Settings):
        super().__init__(target, secret, settings)
        self._pool: Any | None = None

    async def connect(self) -> None:
        if self._pool is not None:
            return
        username = self._secret.username or self.target.username
        try:
            self._pool = await aiomysql.create_pool(
                host=self.target.host,
                port=self.target.port,
                user=username,
                password=self._secret.password,
                db=self.target.database_name or None,
                minsize=self.settings.datasource_pool_min_size,
                maxsize=self.settings.datasource_pool_max_size,
                connect_timeout=round(self.settings.datasource_connect_timeout_seconds) or 1,
                autocommit=True,
                charset="utf8mb4",
            )
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

    def _require_pool(self) -> Any:
        if self._pool is None:
            raise DatasourceConnectionError(details={"dialect": "doris", "reason": "not_connected"})
        return self._pool

    async def _set_session_readonly(self, cursor: Any) -> None:
        await cursor.execute(SET_READONLY_SESSION)

    async def ping(self) -> float:
        pool = self._require_pool()
        started = perf_counter()
        try:
            async with pool.acquire() as conn, conn.cursor() as cursor:
                await self._set_session_readonly(cursor)
                await cursor.execute("SELECT 1")
                await cursor.fetchone()
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None
        return round((perf_counter() - started) * 1000, 2)

    async def server_version(self) -> str:
        pool = self._require_pool()
        try:
            async with pool.acquire() as conn, conn.cursor() as cursor:
                await cursor.execute("SELECT VERSION()")
                row = await cursor.fetchone()
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None
        return str(row[0]) if row else "unknown"

    async def probe_readonly(self) -> ProbeResult:
        pool = self._require_pool()
        started = perf_counter()
        try:
            async with pool.acquire() as conn, conn.cursor() as cursor:
                await self._set_session_readonly(cursor)
                await cursor.execute(START_READONLY_TX)
                try:
                    await cursor.execute("SELECT 1")
                    select_row = await cursor.fetchone()
                    select_ok = bool(select_row) and select_row[0] == 1

                    await cursor.execute("SELECT @@tx_read_only AS tx_read_only")
                    flag_row = await cursor.fetchone()
                    tx_readonly = bool(flag_row) and str(flag_row[0]).lower() in {
                        "1",
                        "on",
                    }

                    write_rejected = False
                    try:
                        await cursor.execute(PROBE_WRITE_SQL)
                    except pymysql.err.OperationalError as exc:
                        write_rejected = _is_readonly_rejection(exc)
                finally:
                    await conn.rollback()
                await cursor.execute("SELECT VERSION()")
                version_row = await cursor.fetchone()
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

        probe = ReadonlyProbe(
            select_ok=select_ok,
            write_rejected=write_rejected,
            tx_readonly=tx_readonly,
        )
        if not probe.ok:
            raise DatasourceProbeError(
                "Read-only probe did not observe the expected guarantees",
                details={"dialect": "doris", "probe": probe.as_dict()},
            )
        return ProbeResult(
            ok=True,
            latency_ms=round((perf_counter() - started) * 1000, 2),
            server_version=str(version_row[0]) if version_row else "unknown",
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
            async with (
                pool.acquire() as conn,
                conn.cursor(aiomysql.DictCursor) as cursor,
            ):
                await self._set_session_readonly(cursor)
                await cursor.execute(sql, params or None)
                fetched = await cursor.fetchmany(limit + 1)
                rows = [dict(row) for row in fetched]
                description = cursor.description or []
                columns = [str(column[0]) for column in description]
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

        truncated = len(rows) > limit
        return SelectResult(columns=columns, rows=rows[:limit], truncated=truncated)

    async def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            await self._pool.wait_closed()
            self._pool = None


# Public mapping helper used by the verification smoke checks.
map_datasource_error = _translate
