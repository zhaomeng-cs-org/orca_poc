"""202612291600: dp_export_sql audit table + task re-guard columns replay."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Iterator

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from tests.conftest import ADMIN_DSN, BACKEND_DIR, TEST_DB_NAME, TEST_DB_URL

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig202612291600"
MIGRATION_DB_URL = (
    make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME).render_as_string(hide_password=False)
)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)


def _run_alembic(*args: str) -> str:
    env = {**os.environ, "SMQ_DATABASE_URL": MIGRATION_DB_URL}
    result = subprocess.run(  # noqa: S603 - fixed argv, not user input
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return f"{result.stdout}\n{result.stderr}"


async def _recreate_database() -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{MIGRATION_DB_NAME}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{MIGRATION_DB_NAME}"')
    finally:
        await conn.close()


async def _columns(table: str) -> set[str]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        rows = await conn.fetch(
            "SELECT column_name FROM information_schema.columns WHERE table_name = $1",
            table,
        )
    finally:
        await conn.close()
    return {row["column_name"] for row in rows}


async def _table_comment(table: str) -> str | None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        return await conn.fetchval("SELECT obj_description($1::regclass, 'pg_class')", table)
    finally:
        await conn.close()


async def _constraints(table: str) -> set[str]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        rows = await conn.fetch(
            "SELECT conname FROM pg_constraint WHERE conrelid = $1::regclass", table
        )
    finally:
        await conn.close()
    return {row["conname"] for row in rows}


@pytest.fixture(scope="module")
def migrated_database() -> Iterator[None]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "head")
        yield
    finally:
        asyncio.run(_recreate_database())


def test_export_sql_schema_and_single_head(migrated_database: None) -> None:
    output = _run_alembic("heads")
    heads = [line for line in output.splitlines() if "(head)" in line]
    assert len(heads) == 1, output
    assert "202701010900" in heads[0]
    _run_alembic("check")

    columns = asyncio.run(_columns("dp_export_sql"))
    assert {
        "id",
        "tenant_id",
        "export_id",
        "turn_id",
        "page_no",
        "executed_sql",
        "row_count",
        "duration_ms",
        "executed_at",
        "re_guarded",
        "policy_diff",
        "error_code",
        "error_message",
        "details",
    } <= columns
    constraints = asyncio.run(_constraints("dp_export_sql"))
    assert "fk_dp_export_sql_export_id_dp_export_task" in constraints
    assert "fk_dp_export_sql_turn_id_dp_query_turn" in constraints
    comment = asyncio.run(_table_comment("dp_export_sql"))
    assert comment is not None and "no cleanup job" in comment

    task_columns = asyncio.run(_columns("dp_export_task"))
    assert {"re_guarded", "policy_diff"} <= task_columns


def test_downgrade_and_reupgrade_are_replayable(migrated_database: None) -> None:
    _run_alembic("downgrade", "202612291500")
    conn_tables = asyncio.run(_columns("dp_export_task"))
    assert "re_guarded" not in conn_tables
    assert "policy_diff" not in conn_tables

    async def _table_exists() -> bool:
        conn = await asyncpg.connect(MIGRATION_DSN)
        try:
            return bool(
                await conn.fetchval("SELECT to_regclass('public.dp_export_sql') IS NOT NULL")
            )
        finally:
            await conn.close()

    assert asyncio.run(_table_exists()) is False

    _run_alembic("upgrade", "head")
    _run_alembic("check")
    assert asyncio.run(_table_exists()) is True
