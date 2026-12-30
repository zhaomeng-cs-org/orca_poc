"""202612301000: cp_datasource.config_fingerprint exists and downgrades cleanly."""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig202612301000"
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


@pytest.fixture(scope="module")
def migrated_database() -> Iterator[None]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "head")
        yield
    finally:
        asyncio.run(_recreate_database())


def test_config_fingerprint_column_and_single_head(migrated_database: None) -> None:
    output = _run_alembic("heads")
    heads = [line for line in output.splitlines() if "(head)" in line]
    assert len(heads) == 1, output
    assert "202612301000" in heads[0]
    _run_alembic("check")

    assert "config_fingerprint" in asyncio.run(_columns("cp_datasource"))

    # Downgrade must remove exactly this column and leave the previous head.
    _run_alembic("downgrade", "202612291600")
    assert "config_fingerprint" not in asyncio.run(_columns("cp_datasource"))
    _run_alembic("upgrade", "head")
    assert "config_fingerprint" in asyncio.run(_columns("cp_datasource"))
