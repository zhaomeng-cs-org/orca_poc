"""202612291200: query-turn per-role usage JSONB is replayable."""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig202612291200"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
PREVIOUS_REVISION = "202612291100"


def _run_alembic(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "SMQ_DATABASE_URL": MIGRATION_DB_URL}
    return subprocess.run(  # noqa: S603 - fixed argv, not user input
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


async def _recreate_database() -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{MIGRATION_DB_NAME}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{MIGRATION_DB_NAME}"')
    finally:
        await conn.close()


async def _drop_database() -> None:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        await conn.execute(f'DROP DATABASE IF EXISTS "{MIGRATION_DB_NAME}" WITH (FORCE)')
    finally:
        await conn.close()


async def _usage_column() -> dict[str, str] | None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        row = await conn.fetchrow(
            "SELECT data_type, udt_name, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_name = 'dp_query_turn' AND column_name = 'usage'"
        )
    finally:
        await conn.close()
    return dict(row) if row is not None else None


@pytest.fixture(scope="module", autouse=True)
def _migration_database() -> Iterator[None]:
    asyncio.run(_recreate_database())
    try:
        yield
    finally:
        asyncio.run(_drop_database())


def test_usage_column_upgrade_downgrade_upgrade_and_check() -> None:
    _run_alembic("upgrade", "head")
    assert asyncio.run(_usage_column()) == {
        "data_type": "jsonb",
        "udt_name": "jsonb",
        "is_nullable": "YES",
    }

    _run_alembic("downgrade", PREVIOUS_REVISION)
    assert asyncio.run(_usage_column()) is None

    _run_alembic("upgrade", "head")
    assert asyncio.run(_usage_column()) is not None

    _run_alembic("check")
