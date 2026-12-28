"""0005: existing users get ``username = email`` before the column is unique."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from tests.conftest import ADMIN_DSN, BACKEND_DIR, TEST_DB_NAME, TEST_DB_URL

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig0005"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
USER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
EMAIL = "legacy-user@example.com"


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


async def _seed_legacy_user() -> None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute(
            "INSERT INTO cp_tenant (id, code, name) VALUES ($1, 'legacy', 'Legacy Tenant')",
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_user (id, tenant_id, email, display_name, password_hash) "
            "VALUES ($1, $2, $3, 'Legacy User', 'x')",
            USER_ID,
            TENANT_ID,
            EMAIL,
        )
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def migrated_0005_database() -> Iterator[str]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "0004")
        asyncio.run(_seed_legacy_user())
        _run_alembic("upgrade", "head")
        yield MIGRATION_DSN
    finally:
        asyncio.run(_drop_database())


async def test_0005_backfills_username_and_enforces_uniqueness(
    migrated_0005_database: str,
) -> None:
    conn = await asyncpg.connect(migrated_0005_database)
    try:
        row = await conn.fetchrow("SELECT email, username FROM cp_user WHERE id = $1", USER_ID)
        assert row is not None
        assert row["username"] == EMAIL
        assert row["email"] == EMAIL

        # NOT NULL + per-tenant uniqueness on the new login identifier.
        null_violation = await conn.fetchval(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'cp_user' AND column_name = 'username' "
            "AND is_nullable = 'NO'"
        )
        assert null_violation == 1

        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                "INSERT INTO cp_user (id, tenant_id, email, username, display_name, "
                "password_hash) VALUES (gen_random_uuid(), $1, 'other@example.com', "
                "$2, 'Other', 'x')",
                TENANT_ID,
                EMAIL,
            )
    finally:
        await conn.close()


async def _username_column_count() -> int:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        count = await conn.fetchval(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'cp_user' AND column_name = 'username'"
        )
        assert isinstance(count, int)
        return count
    finally:
        await conn.close()


def test_0005_downgrade_drops_username() -> None:
    """Downgrade is exercised on its own database so upgrade stays asserted."""
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "head")
        _run_alembic("downgrade", "0004")
        assert asyncio.run(_username_column_count()) == 0
    finally:
        asyncio.run(_drop_database())
