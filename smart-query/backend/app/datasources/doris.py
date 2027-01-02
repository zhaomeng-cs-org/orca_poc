"""Doris datasource adapter over the MySQL protocol (aiomysql).

Read-only guarantees in Doris 4.1.5 come from the *account's grants*, not from
a transaction flag: ``START TRANSACTION READ ONLY`` is a syntax error (1105)
and ``SET SESSION TRANSACTION READ ONLY`` is accepted but does not stop a
privileged user from writing. This adapter therefore proves read-only with two
deterministic checks:

1. **Authorization surface (SHOW GRANTS)** — parse the granted privilege names
   and require a pure read-only set (``Select_priv`` / ``Usage_priv`` on 4.1.5).
2. **Negative write probe** — run a fixed, legal ``CREATE TABLE ... (x TINYINT)``
   that a read-only account is denied; on the unexpected success path it drops
   the probe table immediately and reports ``account_is_writable``.

Placeholders are rendered by the SQL guard; the adapter converts the guard's
``?`` placeholders to aiomysql pyformat ``%s`` at the driver boundary
(see app/sqlguard/doris.py and ``_to_pymysql_pyformat`` below).
Doris is not available locally, so the module is covered by unit tests that
mock the aiomysql pool/cursor boundary and assert SQL + error mapping.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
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

AUTH_ERROR_CODES = frozenset({1044, 1045})
CONNECTION_ERROR_CODES = frozenset({2002, 2003, 2013, 2055})

# Privilege names observed on a pure read-only account in 4.1.5. USAGE is just
# the "can log in" default and SELECT is the read grant; anything else (e.g.
# LOAD_priv/INSERT_priv/CREATE_priv/Admin_priv/Node_priv) means the account can
# write or administer and must fail the read-only probe.
ALLOWED_READ_PRIVS = frozenset({"select_priv", "usage_priv"})

# A read-only rejection in 4.1.5 surfaces as MySQL error 1105 with an
# "Access denied / privilege" message. 1105 is *also* used for syntax errors
# (e.g. "START TRANSACTION READ ONLY"), so we discriminate on the message, not
# the code alone.
_PRIVILEGE_DENIED_MARKERS = ("access denied", "denied to user", "privilege", "is not allowed")


def _to_pymysql_pyformat(sql: str, n_params: int) -> str:
    """Convert positional '?' placeholders to aiomysql pyformat ``%s`` and double
    every literal ``%``.

    The SQL guard emits ``?`` placeholders so sqlglot can re-parse the writeback
    (sqlglot reads ``%s`` as a modulo operator). aiomysql, however, %-formats the
    *entire* statement when parameters are bound, so each ``?`` placeholder must
    become ``%s`` and every literal ``%`` (inside string literals like ``LIKE
    'A%'`` or the modulo operator) must be doubled to ``%%``. Only called when
    ``n_params > 0``; unbound statements execute verbatim.
    """
    out: list[str] = []
    i = 0
    length = len(sql)
    in_string = False
    param_index = 0
    while i < length:
        ch = sql[i]
        if in_string:
            if ch == "'":
                if i + 1 < length and sql[i + 1] == "'":
                    out.append("''")
                    i += 2
                    continue
                in_string = False
                out.append("'")
                i += 1
                continue
            if ch == "\\":
                out.append(ch)
                if i + 1 < length:
                    out.append(sql[i + 1])
                    i += 2
                    continue
                i += 1
                continue
            if ch == "%":
                out.append("%%")
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "?" and param_index < n_params:
            out.append("%s")
            param_index += 1
            i += 1
            continue
        if ch == "%":
            out.append("%%")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


_VALID_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_$]+$")


def _is_readonly_rejection(exc: BaseException) -> bool:
    """True only for a privilege/access denial, never a bare syntax error."""
    if not isinstance(exc, pymysql.err.OperationalError) or not exc.args:
        return False
    message = " ".join(str(part) for part in exc.args[1:]).lower()
    return any(marker in message for marker in _PRIVILEGE_DENIED_MARKERS)


def _parse_show_grants(row: tuple[Any, ...] | list[Any] | None) -> set[str]:
    """Collect granted privilege identifiers (``*_priv``) from a SHOW GRANTS row."""
    privs: set[str] = set()
    if not row:
        return privs
    for cell in row:
        if cell is None:
            continue
        text = str(cell)
        for chunk in re.split(r"[;:,]", text):
            token = chunk.strip()
            if not token:
                continue
            token = token.lower()
            if token.endswith("_priv"):
                privs.add(token)
    return privs


def _translate(exc: BaseException) -> Exception:
    """Map MySQL/Doris failures to stable SMQ-DS error codes (never echo credentials)."""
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

    async def _teardown_pool(self) -> None:
        if self._pool is not None:
            try:
                self._pool.close()
                await self._pool.wait_closed()
            finally:
                self._pool = None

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
                minsize=0,
                maxsize=self.settings.datasource_pool_max_size,
                connect_timeout=round(self.settings.datasource_connect_timeout_seconds) or 1,
                autocommit=True,
                charset="utf8mb4",
            )
            # create_pool with minsize=0 is lazy, so a real connection is forced
            # here: bad credentials / unreachable hosts must fail connect() and
            # map to SMQ-DS-002 / SMQ-DS-001, not be mis-reported as pass.
            async with self._pool.acquire() as conn, conn.cursor() as cursor:
                await self._set_query_timeout(cursor)
                await cursor.execute("SELECT 1")
                await cursor.fetchone()
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            await self._teardown_pool()
            raise _translate(exc) from None

    def _require_pool(self) -> Any:
        if self._pool is None:
            raise DatasourceConnectionError(details={"dialect": "doris", "reason": "not_connected"})
        return self._pool

    async def _set_query_timeout(self, cursor: Any) -> None:
        seconds = max(1, round(self.settings.datasource_statement_timeout_ms / 1000))
        await cursor.execute(f"SET query_timeout = {seconds}")

    async def ping(self) -> float:
        pool = self._require_pool()
        started = perf_counter()
        try:
            async with pool.acquire() as conn, conn.cursor() as cursor:
                await self._set_query_timeout(cursor)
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

    async def _check_grants(self, cursor: Any) -> tuple[bool, str | None]:
        await cursor.execute("SHOW GRANTS")
        row = await cursor.fetchone()
        if not row:
            raise DatasourceProbeError(
                "SHOW GRANTS returned no rows",
                details={"dialect": "doris", "reason": "no_grants"},
            )
        unexpected = sorted(_parse_show_grants(row) - ALLOWED_READ_PRIVS)
        if unexpected:
            return False, unexpected[0]
        return True, None

    async def _probe_write(self, cursor: Any) -> tuple[bool, str]:
        db = self.target.database_name or "default"
        # The db name becomes an unquoted / backtick-quoted identifier in SQL,
        # so it is whitelisted as a bare identifier and never concatenated raw
        # (F1 follow-up L3).  A non-identifier must hard-fail: probing the wrong
        # or an injection-able target is worse than failing closed.
        if not _VALID_IDENTIFIER_RE.fullmatch(db):
            raise DatasourceProbeError(
                "Doris probe database name is not a valid identifier",
                details={"dialect": "doris", "reason": "invalid_probe_db"},
            )
        table = f"smq_probe_ro_{secrets.token_hex(4)}"
        create_sql = f"CREATE TABLE `{db}`.{table} (x TINYINT)"
        try:
            await cursor.execute(create_sql)
        except pymysql.err.OperationalError as exc:
            if _is_readonly_rejection(exc):
                return True, "write_rejected"
            raise DatasourceProbeError(
                "Read-only write probe failed with an unexpected error",
                details={
                    "dialect": "doris",
                    "reason": "write_probe_unexpected",
                    "mysql_code": exc.args[0] if exc.args else None,
                },
            ) from exc
        # Unexpected success: the account can write. Drop the probe table now.
        with contextlib.suppress(pymysql.err.MySQLError):
            await cursor.execute(f"DROP TABLE `{db}`.{table}")
        return False, "account_is_writable"

    async def probe_readonly(self) -> ProbeResult:
        pool = self._require_pool()
        started = perf_counter()
        try:
            async with pool.acquire() as conn, conn.cursor() as cursor:
                await cursor.execute("SELECT 1")
                row = await cursor.fetchone()
                select_ok = bool(row) and row[0] == 1
                grants_ok, grant_reason = await self._check_grants(cursor)
                write_rejected, write_reason = await self._probe_write(cursor)
                await cursor.execute("SELECT VERSION()")
                version_row = await cursor.fetchone()
        except DatasourceProbeError:
            raise
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

        probe = ReadonlyProbe(
            select_ok=select_ok,
            write_rejected=write_rejected,
            grants_ok=grants_ok,
            grant_reason=grant_reason,
        )
        if not probe.ok:
            reasons: list[str] = []
            if not probe.select_ok:
                reasons.append("select_failed")
            if not probe.write_rejected:
                reasons.append(write_reason or "write_allowed")
            if not probe.grants_ok:
                reasons.append(f"grant_denied:{grant_reason}")
            raise DatasourceProbeError(
                "Read-only probe did not observe the expected guarantees",
                details={"dialect": "doris", "probe": probe.as_dict(), "reasons": reasons},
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
                await self._set_query_timeout(cursor)
                execute_sql = _to_pymysql_pyformat(sql, len(params)) if params else sql
                await cursor.execute(execute_sql, params or None)
                fetched = await cursor.fetchmany(limit + 1)
                rows = [dict(row) for row in fetched]
                description = cursor.description or []
                columns = [str(column[0]) for column in description]
        except (pymysql.err.MySQLError, OSError, TimeoutError) as exc:
            raise _translate(exc) from None

        truncated = len(rows) > limit
        return SelectResult(columns=columns, rows=rows[:limit], truncated=truncated)

    async def close(self) -> None:
        await self._teardown_pool()


# Public mapping helper used by the verification smoke checks.
map_datasource_error = _translate
