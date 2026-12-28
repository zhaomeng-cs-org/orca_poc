"""Doris adapter boundary tests (aiomysql mocked; no real Doris available)."""

from __future__ import annotations

from typing import Any

import aiomysql
import pymysql
import pytest
from app.core.config import Settings
from app.core.errors import (
    DatasourceAuthError,
    DatasourceConnectionError,
    DatasourceTimeoutError,
)
from app.datasources import doris
from app.datasources.base import DatasourceTarget, ResolvedSecret

TARGET = DatasourceTarget(
    dialect="doris",
    host="doris.internal",
    port=9030,
    database_name="analytics",
    username="smq",
    secret_ref="env:SMQ_TEST_DORIS_SECRET",
)
SECRET = ResolvedSecret(username="smq", password="not-logged")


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
        self._conn.executed.append(sql)
        if self._conn.fail_on and self._conn.fail_on in sql:
            raise self._conn.fail_error
        if sql == doris.PROBE_WRITE_SQL and self._conn.reject_write:
            raise pymysql.err.OperationalError(
                1792, "Cannot execute statement in a READ ONLY transaction"
            )
        if sql == "SELECT 1" or "tx_read_only" in sql:
            self._rows = [(1,)]
        elif "VERSION()" in sql:
            self._rows = [("5.7.99-doris",)]
        elif self._conn.select_rows:
            self._rows = list(self._conn.select_rows)
            self.description = [("n", 3, None, None, None, None, None)]

    async def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    async def fetchmany(self, size: int) -> list[Any]:
        return self._rows[:size]


class FakeConnection:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self.rollbacks = 0
        self.reject_write = True
        self.select_rows: list[Any] = []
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
    return adapter, fake_pool


async def test_probe_uses_readonly_session_and_rejects_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = FakePool()
    adapter, _ = await _adapter(monkeypatch, pool)
    result = await adapter.probe_readonly()

    assert result.ok is True
    assert result.probe.select_ok is True
    assert result.probe.write_rejected is True
    assert result.probe.tx_readonly is True
    assert result.server_version == "5.7.99-doris"
    assert doris.SET_READONLY_SESSION in pool.conn.executed
    assert doris.START_READONLY_TX in pool.conn.executed
    assert doris.PROBE_WRITE_SQL in pool.conn.executed
    assert pool.conn.rollbacks >= 1
    await adapter.close()
    assert pool.closed is True


async def test_run_select_truncates(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    pool.conn.select_rows = [{"n": index} for index in range(6)]
    adapter, _ = await _adapter(monkeypatch, pool)
    result = await adapter.run_select("SELECT n FROM t", row_limit=3)

    assert result.row_count == 3
    assert result.truncated is True
    assert result.columns == ["n"]
    assert doris.SET_READONLY_SESSION in pool.conn.executed
    await adapter.close()


async def test_run_select_caps_at_configured_maximum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = FakePool()
    pool.conn.select_rows = [{"n": index} for index in range(6)]
    adapter, _ = await _adapter(monkeypatch, pool)
    result = await adapter.run_select("SELECT n FROM t", row_limit=10_000)

    assert result.row_count == 6
    assert result.truncated is False
    await adapter.close()


async def test_auth_error_on_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(DatasourceAuthError) as caught:
        await _adapter(
            monkeypatch,
            connect_error=pymysql.err.OperationalError(1045, "Access denied"),
        )
    assert caught.value.code == "SMQ-DS-002"
    assert "Access denied" not in caught.value.message


async def test_connection_error_on_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    pool.conn.fail_on = "SET SESSION"
    pool.conn.fail_error = pymysql.err.OperationalError(2003, "Can't connect")
    adapter, _ = await _adapter(monkeypatch, pool)
    with pytest.raises(DatasourceConnectionError) as caught:
        await adapter.ping()
    assert caught.value.code == "SMQ-DS-001"
    await adapter.close()


async def test_timeout_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    pool.conn.fail_on = "SET SESSION"
    pool.conn.fail_error = TimeoutError()
    adapter, _ = await _adapter(monkeypatch, pool)
    with pytest.raises(DatasourceTimeoutError) as caught:
        await adapter.ping()
    assert caught.value.code == "SMQ-DS-003"
    await adapter.close()
