"""202612291300: cp_outbox is replayable (upgrade -> downgrade -> upgrade)."""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig202612291300"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
PREVIOUS_REVISION = "202612291200"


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


async def _outbox_columns() -> dict[str, str]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        rows = await conn.fetch(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = 'cp_outbox'"
        )
    finally:
        await conn.close()
    return {row["column_name"]: row["data_type"] for row in rows}


@pytest.fixture(scope="module", autouse=True)
def _migration_database() -> Iterator[None]:
    asyncio.run(_recreate_database())
    try:
        yield
    finally:
        asyncio.run(_drop_database())


def test_outbox_table_upgrade_downgrade_upgrade_and_check() -> None:
    _run_alembic("upgrade", "head")

    columns = asyncio.run(_outbox_columns())
    assert {"event_id", "event_type", "payload", "status", "attempts", "sent_at"} <= set(columns)
    assert columns["payload"] == "jsonb"
    assert columns["status"] == "character varying"

    _run_alembic("downgrade", PREVIOUS_REVISION)
    assert asyncio.run(_outbox_columns()) == {}

    _run_alembic("upgrade", "head")
    assert asyncio.run(_outbox_columns())

    _run_alembic("check")
