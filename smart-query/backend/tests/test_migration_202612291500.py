"""202612291500: dp_query_sql audit + export SQL provenance is replayable."""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig202612291500"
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


async def _constraints(table: str) -> set[str]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        rows = await conn.fetch(
            "SELECT conname FROM pg_constraint WHERE conrelid = $1::regclass",
            table,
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


def test_upgrade_head_has_single_head(migrated_database: None) -> None:
    output = _run_alembic("heads")
    heads = [line for line in output.splitlines() if "(head)" in line]
    assert len(heads) == 1, output
    assert "202612301000" in heads[0]


def test_audit_columns_and_unique_turn_id(migrated_database: None) -> None:
    columns = asyncio.run(_columns("dp_query_sql"))
    assert {
        "draft_sql",
        "rewritten_sql",
        "release_id",
        "error_code",
        "details",
        "perm_fp",
        "role_snapshot",
        "duration_ms",
        "row_count",
        "status",
        "tenant_id",
    } <= columns
    assert "sql_text" not in columns
    constraints = asyncio.run(_constraints("dp_query_sql"))
    assert "uq_dp_query_sql_turn_id" in constraints


def test_export_task_stores_server_sql(migrated_database: None) -> None:
    columns = asyncio.run(_columns("dp_export_task"))
    assert {"guarded_sql", "source_sql", "sql_ir_hash"} <= columns
    assert "sql_text" not in columns


def test_downgrade_and_reupgrade_are_replayable(migrated_database: None) -> None:
    _run_alembic("downgrade", "202612291400")
    columns = asyncio.run(_columns("dp_query_sql"))
    assert "sql_text" in columns
    assert "rewritten_sql" not in columns
    export_columns = asyncio.run(_columns("dp_export_task"))
    assert "sql_text" in export_columns
    assert "source_sql" not in export_columns

    _run_alembic("upgrade", "head")
    _run_alembic("check")
    assert "rewritten_sql" in asyncio.run(_columns("dp_query_sql"))
