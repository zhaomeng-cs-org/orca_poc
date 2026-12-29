"""202612291100: query-turn clarification column and history index are replayable.

The M2 session migration was renumbered from the branch-local ``0009`` to
``202612291100`` so it descends from M1's ``0009_agent_active_unique``.
"""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig202612291100"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

PREVIOUS_REVISION = "0009"
INDEX_NAME = "ix_dp_query_turn_tenant_id_created_at"


def _run_alembic(*args: str) -> None:
    env = {**os.environ, "SMQ_DATABASE_URL": MIGRATION_DB_URL}
    subprocess.run(  # noqa: S603 - fixed argv, not user input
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


async def _schema() -> tuple[set[str], set[str]]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        columns = {
            row["column_name"]
            for row in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name='dp_query_turn'"
            )
        }
        indexes = {
            row["indexname"]
            for row in await conn.fetch(
                "SELECT indexname FROM pg_indexes WHERE tablename='dp_query_turn'"
            )
        }
        return columns, indexes
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def migrated_clarification_database() -> Iterator[str]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", PREVIOUS_REVISION)
        columns, indexes = asyncio.run(_schema())
        assert "clarification" not in columns
        assert INDEX_NAME not in indexes
        _run_alembic("upgrade", "head")
        _run_alembic("check")
        yield MIGRATION_DSN
    finally:
        asyncio.run(_drop_database())


def test_clarification_adds_column_and_index(migrated_clarification_database: str) -> None:
    del migrated_clarification_database
    columns, indexes = asyncio.run(_schema())
    assert "clarification" in columns
    assert INDEX_NAME in indexes


def test_clarification_downgrade_and_reupgrade() -> None:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "head")
        _run_alembic("downgrade", PREVIOUS_REVISION)
        columns, indexes = asyncio.run(_schema())
        assert "clarification" not in columns
        assert INDEX_NAME not in indexes

        _run_alembic("upgrade", "head")
        _run_alembic("check")
        columns, indexes = asyncio.run(_schema())
        assert "clarification" in columns
        assert INDEX_NAME in indexes
    finally:
        asyncio.run(_drop_database())
