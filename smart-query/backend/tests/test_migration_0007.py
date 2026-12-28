"""0007: legacy 0002 semantic rows survive the reshape to M1 columns."""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig0007"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

TENANT_ID = uuid.UUID("55555555-5555-5555-5555-555555555555")
DATASOURCE_ID = uuid.UUID("66666666-6666-6666-6666-666666666666")
MODEL_ID = uuid.UUID("77777777-7777-7777-7777-777777777777")
TABLE_ID = uuid.UUID("88888888-8888-8888-8888-888888888888")
COLUMN_ID = uuid.UUID("99999999-9999-9999-9999-999999999999")
METRIC_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
SYNONYM_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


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


async def _seed_legacy_semantic() -> None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute(
            "INSERT INTO cp_tenant (id, code, name) VALUES ($1, 'legacy', 'Legacy')",
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_datasource (id, tenant_id, code, name, dialect, host, port, "
            "database_name, username, secret_ref, status) "
            "VALUES ($1, $2, 'legacy_pg', 'legacy pg', 'pg', 'localhost', 5432, "
            "'smq', 'smq', 'env:LEGACY', 'unknown')",
            DATASOURCE_ID,
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_semantic_model "
            "(id, tenant_id, datasource_id, name, description, version, status, config) "
            "VALUES ($1, $2, $3, 'legacy_model', 'legacy', 1, 'draft', "
            '\'{"schema_name": "silver"}\'::jsonb)',
            MODEL_ID,
            TENANT_ID,
            DATASOURCE_ID,
        )
        await conn.execute(
            "INSERT INTO cp_semantic_table "
            "(id, tenant_id, semantic_model_id, name, physical_table, description, config) "
            "VALUES ($1, $2, $3, '订单', 'orders', 'order facts', '{}'::jsonb)",
            TABLE_ID,
            TENANT_ID,
            MODEL_ID,
        )
        await conn.execute(
            "INSERT INTO cp_semantic_column "
            "(id, tenant_id, semantic_table_id, name, physical_column, data_type, "
            "is_dimension, is_measure, config) "
            "VALUES ($1, $2, $3, '区域', 'region', 'varchar', true, false, '{}'::jsonb)",
            COLUMN_ID,
            TENANT_ID,
            TABLE_ID,
        )
        await conn.execute(
            "INSERT INTO cp_metric "
            "(id, tenant_id, semantic_model_id, code, name, expression, status, config) "
            "VALUES ($1, $2, $3, 'gmv', 'GMV', 'orders.amount', 'draft', '{}'::jsonb)",
            METRIC_ID,
            TENANT_ID,
            MODEL_ID,
        )
        await conn.execute(
            "INSERT INTO cp_synonym (id, tenant_id, term, target_type, target_id, weight) "
            "VALUES ($1, $2, '成交额', 'metric', $3, 1.0)",
            SYNONYM_ID,
            TENANT_ID,
            METRIC_ID,
        )
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def migrated_0007_database() -> Iterator[str]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "0006")
        asyncio.run(_seed_legacy_semantic())
        _run_alembic("upgrade", "head")
        yield MIGRATION_DSN
    finally:
        asyncio.run(_drop_database())


async def test_0007_preserves_and_reshapes_semantic_rows(
    migrated_0007_database: str,
) -> None:
    conn = await asyncpg.connect(migrated_0007_database)
    try:
        model = await conn.fetchrow(
            "SELECT name, dialect, schema_name, datasource_id FROM cp_semantic_model WHERE id=$1",
            MODEL_ID,
        )
        assert model is not None
        assert model["name"] == "legacy_model"
        assert model["dialect"] == "pg"
        assert model["schema_name"] == "silver"
        assert model["datasource_id"] == DATASOURCE_ID

        table = await conn.fetchrow(
            "SELECT model_id, table_name, business_name, comment, pk_columns, is_visible "
            "FROM cp_semantic_table WHERE id=$1",
            TABLE_ID,
        )
        assert table is not None
        assert table["model_id"] == MODEL_ID
        assert table["table_name"] == "orders"
        assert table["business_name"] == "订单"
        assert table["comment"] == "order facts"
        assert list(table["pk_columns"]) == []
        assert table["is_visible"] is True

        column = await conn.fetchrow(
            "SELECT table_id, column_name, business_name, semantic_type, pii_level "
            "FROM cp_semantic_column WHERE id=$1",
            COLUMN_ID,
        )
        assert column is not None
        assert column["table_id"] == TABLE_ID
        assert column["column_name"] == "region"
        assert column["business_name"] == "区域"
        assert column["semantic_type"] == "dimension"
        assert column["pii_level"] == "L0"

        metric = await conn.fetchrow(
            "SELECT model_id, code, expression_sql, format_config FROM cp_metric WHERE id=$1",
            METRIC_ID,
        )
        assert metric is not None
        assert metric["model_id"] == MODEL_ID
        assert metric["expression_sql"] == "orders.amount"
        assert metric["format_config"] == "{}"

        assert await conn.fetchval("SELECT count(*) FROM cp_metric_dimension") == 0
        synonym = await conn.fetchrow(
            "SELECT target_type, target_id, term FROM cp_synonym WHERE id=$1", SYNONYM_ID
        )
        assert synonym is not None
        assert synonym["target_type"] == "metric"
        assert synonym["target_id"] == METRIC_ID
        assert synonym["term"] == "成交额"
    finally:
        await conn.close()


async def _legacy_shape() -> dict[str, object]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        table = await conn.fetchrow(
            "SELECT physical_table, name FROM cp_semantic_table WHERE id=$1", TABLE_ID
        )
        column = await conn.fetchrow(
            "SELECT physical_column, name FROM cp_semantic_column WHERE id=$1", COLUMN_ID
        )
        metric = await conn.fetchrow("SELECT expression FROM cp_metric WHERE id=$1", METRIC_ID)
        assert table is not None and column is not None and metric is not None
        return {
            "physical_table": table["physical_table"],
            "table_name": table["name"],
            "physical_column": column["physical_column"],
            "column_name": column["name"],
            "expression": metric["expression"],
        }
    finally:
        await conn.close()


def test_0007_downgrade_restores_legacy_columns() -> None:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "0006")
        asyncio.run(_seed_legacy_semantic())
        _run_alembic("upgrade", "head")
        _run_alembic("downgrade", "0006")
        legacy = asyncio.run(_legacy_shape())
        assert legacy["physical_table"] == "orders"
        assert legacy["table_name"] == "订单"
        assert legacy["physical_column"] == "region"
        assert legacy["column_name"] == "区域"
        assert legacy["expression"] == "orders.amount"
    finally:
        asyncio.run(_drop_database())
