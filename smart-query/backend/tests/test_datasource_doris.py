"""Doris adapter boundary tests (aiomysql mocked; real 4.1.5 behaviour recorded
in docs/ADR-0011)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import aiomysql
import pymysql
import pytest
from app.core.config import Settings
from app.core.errors import (
    DatasourceAuthError,
    DatasourceConnectionError,
    DatasourceProbeError,
    DatasourceTimeoutError,
)
from app.datasources import doris
from app.datasources.base import DatasourceTarget, ReadonlyProbe, ResolvedSecret
from app.schemas.datasources import ProbeDetails, ProbeResponse
from fastapi.encoders import jsonable_encoder

TARGET = DatasourceTarget(
    dialect="doris",
    host="doris.internal",
    port=9030,
    database_name="analytics",
    username="smq",
    secret_ref="env:SMQ_TEST_DORIS_SECRET",
)
SECRET = ResolvedSecret(username="smq", password="not-logged")

# A pure read-only SHOW GRANTS row seen on 4.1.5 (DatabasePrivs + WorkloadGroupPrivs).
READ_ONLY_GRANTS_ROW = (
    "'smq_ro'@'%'",
    "",
    "Yes",
    None,
    "",
    None,
    None,
    "internal.information_schema: Select_priv; internal.mysql: Select_priv; "
    "internal.analytics: Select_priv",
    None,
    None,
    None,
    None,
    None,
    None,
    "normal: Usage_priv",
    None,
)

# A write-capable SHOW GRANTS row (GlobalPrivs Node_priv/Admin_priv).
WRITE_GRANTS_ROW = (
    "'root'@'%'",
    "ROOT",
    "No",
    None,
    "operator",
    "Node_priv,Admin_priv",
    None,
    "internal.information_schema: Select_priv; internal.mysql: Select_priv",
    None,
    None,
    None,
    None,
    None,
    None,
    "normal: Usage_priv",
    None,
)


class FakeCursor:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn
        self._rows: list[Any] = []
        self.description: list[tuple[Any, ...]] = []

    async def __aenter__(self) -> FakeCursor:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def execute(self, sql: str, params: Any = None) -> None:
        self._conn.executed.append((sql, params))
        if self._conn.fail_on and self._conn.fail_on in sql:
            raise self._conn.fail_error
        if sql.upper().startswith("CREATE TABLE") and self._conn.reject_write:
            raise pymysql.err.OperationalError(
                1105,
                "errCode = 2, detailMessage = Access denied; you need (at least one of) "
                "the (CREATE) privilege(s) for this operation",
            )
        if self._conn.grants_row is not None and sql == "SHOW GRANTS":
            self._rows = [self._conn.grants_row]
        elif sql.upper().startswith("DROP TABLE") and not self._conn.reject_write:
            self._conn.dropped_tables.append(sql)
            self._rows = []
        elif "SELECT 1" in sql or "tx_read_only" in sql:
            self._rows = [(1,)]
        elif "VERSION()" in sql:
            self._rows = [("5.7.99-doris",)]
        elif self._conn.select_rows is not None:
            self._rows = list(self._conn.select_rows)
            self.description = [("n", 3, None, None, None, None, None)]

    async def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    async def fetchmany(self, size: int) -> list[Any]:
        return self._rows[:size]


class FakeConnection:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.rollbacks = 0
        self.reject_write = True
        self.grants_row: tuple[Any, ...] | None = READ_ONLY_GRANTS_ROW
        self.select_rows: list[Any] | None = []
        self.dropped_tables: list[str] = []
        self.fail_on: str | None = None
        self.fail_error: BaseException = RuntimeError("boom")

    def cursor(self, _cursor_type: Any = None) -> FakeCursor:
        return FakeCursor(self)

    async def rollback(self) -> None:
        self.rollbacks += 1

    async def __aenter__(self) -> FakeConnection:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


class FakePool:
    def __init__(self, conn: FakeConnection | None = None) -> None:
        self.conn = conn or FakeConnection()
        self.closed = False

    def acquire(self) -> FakeConnection:
        return self.conn

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


async def _adapter(
    monkeypatch: pytest.MonkeyPatch,
    pool: FakePool | None = None,
    *,
    connect_error: BaseException | None = None,
) -> tuple[doris.DorisAdapter, FakePool | None]:
    fake_pool = pool
    calls: list[dict[str, Any]] = []

    async def fake_create_pool(**kwargs: Any) -> FakePool:
        calls.append(kwargs)
        if connect_error is not None:
            raise connect_error
        return fake_pool or FakePool()

    monkeypatch.setattr(aiomysql, "create_pool", fake_create_pool)
    adapter = doris.DorisAdapter(TARGET, SECRET, Settings())
    await adapter.connect()
    return adapter, fake_pool or FakePool()


async def test_connect_forces_a_real_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    adapter, _ = await _adapter(monkeypatch, pool)
    sqls = [sql for sql, _ in pool.conn.executed]
    # connect() performs SET query_timeout + SELECT 1 (the lazy pool is forced).
    assert any("SELECT 1" in s for s in sqls)
    assert any(s.startswith("SET query_timeout") for s in sqls)
    await adapter.close()
    assert pool.closed is True


async def test_connect_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    adapter, _ = await _adapter(monkeypatch, pool)
    await adapter.connect()  # second call must be a no-op
    assert len([s for s, _ in pool.conn.executed if "SELECT 1" in s]) == 1
    await adapter.close()


async def test_connect_maps_bad_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake = FakePool()

    async def fake_create_pool(**kwargs: Any) -> FakePool:
        # create_pool is lazy; the *acquire* inside connect() is what fails.
        pool = _fake

        def bad_acquire() -> FakeConnection:
            raise pymysql.err.OperationalError(1045, "Access denied")

        pool.acquire = bad_acquire  # type: ignore[method-assign]
        return pool

    monkeypatch.setattr(aiomysql, "create_pool", fake_create_pool)
    adapter = doris.DorisAdapter(TARGET, SECRET, Settings())
    with pytest.raises(DatasourceAuthError) as caught:
        await adapter.connect()
    assert caught.value.code == "SMQ-DS-002"


async def test_connect_maps_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake = FakePool()

    async def fake_create_pool(**kwargs: Any) -> FakePool:
        pool = _fake

        def bad_acquire() -> FakeConnection:
            raise pymysql.err.OperationalError(2003, "Can't connect")

        pool.acquire = bad_acquire  # type: ignore[method-assign]
        return pool

    monkeypatch.setattr(aiomysql, "create_pool", fake_create_pool)
    adapter = doris.DorisAdapter(TARGET, SECRET, Settings())
    with pytest.raises(DatasourceConnectionError) as caught:
        await adapter.connect()
    assert caught.value.code == "SMQ-DS-001"


async def test_probe_readonly_passes_for_read_only_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = FakePool()
    adapter, _ = await _adapter(monkeypatch, pool)
    result = await adapter.probe_readonly()
    assert result.ok is True
    assert result.probe.select_ok is True
    assert result.probe.write_rejected is True
    assert result.probe.grants_ok is True
    assert result.probe.grant_reason is None
    assert result.server_version == "5.7.99-doris"
    assert "SHOW GRANTS" in [sql for sql, _ in pool.conn.executed]
    assert any(sql.upper().startswith("CREATE TABLE") for sql, _ in pool.conn.executed)
    await adapter.close()


def test_probe_response_serializes_for_doris_success() -> None:
    """R1 regression: POST /test on a successful Doris probe must not 500.

    A successful Doris probe carries tx_readonly=None (the transaction
    read-only axis is not applicable) plus grants_ok. Round-tripping through the
    same ProbeResponse path the /test endpoint uses must serialise cleanly with
    the probe fields complete and no 500.
    """
    probe = ReadonlyProbe(select_ok=True, write_rejected=True, grants_ok=True, grant_reason=None)
    resp = ProbeResponse(
        ok=True,
        latency_ms=1.25,
        server_version="5.7.99-doris",
        probe=ProbeDetails(**probe.as_dict()),
    )
    # jsonable_encoder is how FastAPI serialises the response_model.
    payload = jsonable_encoder(resp)
    assert payload["ok"] is True
    assert payload["probe"]["select_ok"] is True
    assert payload["probe"]["write_rejected"] is True
    assert payload["probe"]["grants_ok"] is True
    # tx_readonly is not applicable for Doris and is omitted (None), never false.
    assert "tx_readonly" not in payload["probe"]
    assert resp.probe.tx_readonly is None


async def test_probe_fails_on_invalid_database_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """L3: a non-identifier db name must hard-fail SMQ-DS-005 before any write."""
    pool = FakePool()
    adapter, _ = await _adapter(monkeypatch, pool)
    adapter.target = replace(TARGET, database_name="bad db; DROP TABLE x")
    with pytest.raises(DatasourceProbeError) as caught:
        await adapter.probe_readonly()
    assert caught.value.code == "SMQ-DS-005"
    assert caught.value.details["reason"] == "invalid_probe_db"
    # No CREATE TABLE write probe may have been attempted.
    assert not any(sql.upper().startswith("CREATE TABLE") for sql, _ in pool.conn.executed)
    await adapter.close()


async def test_probe_write_backticks_quotes_db_identifier() -> None:
    """L3: the probe db name must be backtick-quoted in the CREATE/DROP SQL."""
    pool = FakePool()
    pool.conn.reject_write = False  # the unexpected-success path (drops the table)
    adapter = doris.DorisAdapter(TARGET, SECRET, Settings())
    cursor = pool.conn.cursor()  # reuse the fake cursor / executed log
    result = await adapter._probe_write(cursor)
    assert result == (False, "account_is_writable")
    creates = [sql for sql, _ in pool.conn.executed if sql.upper().startswith("CREATE TABLE")]
    drops = [sql for sql, _ in pool.conn.executed if sql.upper().startswith("DROP TABLE")]
    assert creates and creates[0].startswith("CREATE TABLE `analytics`.")
    assert drops and drops[0].startswith("DROP TABLE `analytics`.")


async def test_probe_readonly_denies_write_grants(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    pool.conn.grants_row = WRITE_GRANTS_ROW
    adapter, _ = await _adapter(monkeypatch, pool)
    with pytest.raises(DatasourceProbeError) as caught:
        await adapter.probe_readonly()
    details = caught.value.details
    assert details["probe"]["grants_ok"] is False
    assert details["probe"]["grant_reason"] in {"admin_priv", "node_priv"}
    await adapter.close()


async def test_probe_readonly_fails_when_write_succeeds_and_drops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = FakePool()
    pool.conn.reject_write = False
    adapter, _ = await _adapter(monkeypatch, pool)
    with pytest.raises(DatasourceProbeError) as caught:
        await adapter.probe_readonly()
    assert caught.value.details["probe"]["write_rejected"] is False
    assert "account_is_writable" in caught.value.details["reasons"]
    # The probe table must have been cleaned up.
    assert any(sql.upper().startswith("DROP TABLE") for sql, _ in pool.conn.executed)
    await adapter.close()


def test_is_readonly_rejection_distinguishes_access_denied() -> None:
    denied = pymysql.err.OperationalError(
        1105, "errCode = 2, detailMessage = Access denied ... (CREATE) privilege"
    )
    assert doris._is_readonly_rejection(denied) is True
    # The old syntax error (START TRANSACTION READ ONLY) must NOT be a write rejection.
    syntax = pymysql.err.OperationalError(
        1105, "errCode = 2, detailMessage = \nmismatched input 'READ' ..."
    )
    assert doris._is_readonly_rejection(syntax) is False
    assert doris._is_readonly_rejection(RuntimeError("boom")) is False


def test_parse_show_grants() -> None:
    assert doris._parse_show_grants(READ_ONLY_GRANTS_ROW) == {"select_priv", "usage_priv"}
    assert doris._parse_show_grants(WRITE_GRANTS_ROW) == {
        "select_priv",
        "usage_priv",
        "node_priv",
        "admin_priv",
    }
    assert doris._parse_show_grants(None) == set()


async def test_run_select_truncates(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    pool.conn.select_rows = [{"n": index} for index in range(6)]
    adapter, _ = await _adapter(monkeypatch, pool)
    result = await adapter.run_select("SELECT n FROM t", row_limit=3)
    assert result.row_count == 3
    assert result.truncated is True
    assert result.columns == ["n"]
    await adapter.close()


async def test_run_select_binds_params_as_pymysql_pyformat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = FakePool()
    pool.conn.select_rows = [{"n": index} for index in range(3)]
    adapter, _ = await _adapter(monkeypatch, pool)
    await adapter.run_select(
        "SELECT n FROM t WHERE city = ? AND city LIKE '%x%' AND n % ? = 0",
        ("beijing", 2),
        row_limit=10,
    )
    executed = pool.conn.executed
    # find the actual select (not SET query_timeout)
    select_sql = next(sql for sql, _ in executed if "FROM t" in sql)
    assert "city = %s" in select_sql
    assert "LIKE '%%x%%'" in select_sql
    assert "n %% %s = 0" in select_sql
    await adapter.close()


async def test_run_select_caps_at_configured_maximum(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    pool.conn.select_rows = [{"n": index} for index in range(6)]
    adapter, _ = await _adapter(monkeypatch, pool)
    result = await adapter.run_select("SELECT n FROM t", row_limit=10_000)
    assert result.row_count == 6
    assert result.truncated is False
    await adapter.close()


async def test_connection_error_on_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    adapter, _ = await _adapter(monkeypatch, pool)
    pool.conn.fail_on = "SET query_timeout"
    pool.conn.fail_error = pymysql.err.OperationalError(2003, "Can't connect")
    with pytest.raises(DatasourceConnectionError) as caught:
        await adapter.ping()
    assert caught.value.code == "SMQ-DS-001"
    await adapter.close()


async def test_timeout_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    adapter, _ = await _adapter(monkeypatch, pool)
    pool.conn.fail_on = "SET query_timeout"
    pool.conn.fail_error = TimeoutError()
    with pytest.raises(DatasourceTimeoutError) as caught:
        await adapter.ping()
    assert caught.value.code == "SMQ-DS-003"
    await adapter.close()
