"""0006: legacy ``type``/``config`` datasource rows become structured columns."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from tests.conftest import ADMIN_DSN, BACKEND_DIR, TEST_DB_NAME, TEST_DB_URL

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig0006"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

TENANT_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
DATASOURCE_ID = uuid.UUID("44444444-4444-4444-4444-444444444444")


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


async def _seed_legacy_datasource() -> None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute(
            "INSERT INTO cp_tenant (id, code, name) VALUES ($1, 'legacy', 'Legacy Tenant')",
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_datasource (id, tenant_id, name, type, config, secret_ref) "
            "VALUES ($1, $2, 'orders', 'doris', "
            "$3::jsonb, 'env:LEGACY_DS')",
            DATASOURCE_ID,
            TENANT_ID,
            '{"host": "doris.internal", "port": 9031, "database": "analytics", '
            '"schema": "ads", "username": "smq_ro", "description": "legacy row"}',
        )
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def migrated_0006_database() -> Iterator[str]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "0005")
        asyncio.run(_seed_legacy_datasource())
        _run_alembic("upgrade", "head")
        yield MIGRATION_DSN
    finally:
        asyncio.run(_drop_database())


async def test_0006_backfills_structured_datasource_columns(
    migrated_0006_database: str,
) -> None:
    conn = await asyncpg.connect(migrated_0006_database)
    try:
        row = await conn.fetchrow(
            "SELECT code, dialect, host, port, database_name, schema_name, username, "
            "description, status, secret_ref, verification_status "
            "FROM cp_datasource WHERE id = $1",
            DATASOURCE_ID,
        )
        assert row is not None
        assert row["code"] == "orders"
        assert row["dialect"] == "doris"
        assert row["host"] == "doris.internal"
        assert row["port"] == 9031
        assert row["database_name"] == "analytics"
        assert row["schema_name"] == "ads"
        assert row["username"] == "smq_ro"
        assert row["description"] == "legacy row"
        assert row["status"] == "unknown"
        assert row["secret_ref"] == "env:LEGACY_DS"
        assert row["verification_status"] == "unverified"

        nullable = await conn.fetchval(
            "SELECT is_nullable FROM information_schema.columns "
            "WHERE table_name='cp_datasource' AND column_name='secret_ref'"
        )
        assert nullable == "NO"
    finally:
        await conn.close()


async def _legacy_columns() -> dict[str, object]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        row = await conn.fetchrow(
            "SELECT type, config FROM cp_datasource WHERE id = $1", DATASOURCE_ID
        )
        assert row is not None
        return {"type": row["type"], "config": row["config"]}
    finally:
        await conn.close()


def test_0006_downgrade_restores_type_and_config() -> None:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "head")
        asyncio.run(_seed_legacy_datasource_after_head())
        _run_alembic("downgrade", "0005")
        legacy = asyncio.run(_legacy_columns())
        assert legacy["type"] == "doris"
        config = legacy["config"]
        if isinstance(config, str):
            config = json.loads(config)
        assert isinstance(config, dict)
        assert config["host"] == "doris.internal"
        assert config["database"] == "analytics"
        assert config["username"] == "smq_ro"
    finally:
        asyncio.run(_drop_database())


async def _seed_legacy_datasource_after_head() -> None:
    """Seed through the new schema, then let downgrade rebuild type/config."""
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute(
            "INSERT INTO cp_tenant (id, code, name) VALUES ($1, 'legacy', 'Legacy Tenant')",
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_datasource (id, tenant_id, code, name, dialect, host, port, "
            "database_name, schema_name, username, secret_ref, status) "
            "VALUES ($1, $2, 'orders', 'orders', 'doris', 'doris.internal', 9031, "
            "'analytics', 'ads', 'smq_ro', 'env:LEGACY_DS', 'ok')",
            DATASOURCE_ID,
            TENANT_ID,
        )
    finally:
        await conn.close()
