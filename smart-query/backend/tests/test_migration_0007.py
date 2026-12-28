"""0007: legacy 0002 semantic rows survive the reshape to M1 columns."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from app.models.semantic import SemanticModel
from app.schemas.semantic import ImportRequest
from app.services.semantic_import import import_semantic
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from tests.conftest import ADMIN_DSN, BACKEND_DIR, TEST_DB_NAME, TEST_DB_URL

FIXTURES = Path(__file__).parent / "fixtures"
MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig0007"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

TENANT_ID = uuid.UUID("55555555-5555-5555-5555-555555555555")
DATASOURCE_ID = uuid.UUID("66666666-6666-6666-6666-666666666666")
MODEL_ID = uuid.UUID("77777777-7777-7777-7777-777777777777")
MODEL_CONFIG_ID = uuid.UUID("77777777-7777-7777-7777-777777777778")
TABLE_ID = uuid.UUID("88888888-8888-8888-8888-888888888888")
COLUMN_ID = uuid.UUID("99999999-9999-9999-9999-999999999999")
METRIC_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ACTIVE_METRIC_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaab")
ARCHIVED_METRIC_ID = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaac")
SYNONYM_ID = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
USER_ID = uuid.UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")

LEGACY_COLUMNS = {
    "cp_semantic_model": {"config"},
    "cp_semantic_table": {"physical_schema", "config"},
    "cp_semantic_column": {"is_dimension", "is_measure", "config"},
    "cp_metric": {"format", "unit", "config"},
}

_ADD_LEGACY_SQL = (
    "ALTER TABLE cp_semantic_model ADD COLUMN config jsonb NOT NULL DEFAULT '{}'::jsonb",
    "ALTER TABLE cp_semantic_table ADD COLUMN physical_schema varchar(128)",
    "ALTER TABLE cp_semantic_table ADD COLUMN config jsonb NOT NULL DEFAULT '{}'::jsonb",
    "ALTER TABLE cp_semantic_column ADD COLUMN is_dimension boolean NOT NULL DEFAULT false",
    "ALTER TABLE cp_semantic_column ADD COLUMN is_measure boolean NOT NULL DEFAULT false",
    "ALTER TABLE cp_semantic_column ADD COLUMN config jsonb NOT NULL DEFAULT '{}'::jsonb",
    "ALTER TABLE cp_metric ADD COLUMN format varchar(64)",
    "ALTER TABLE cp_metric ADD COLUMN unit varchar(32)",
    "ALTER TABLE cp_metric ADD COLUMN config jsonb NOT NULL DEFAULT '{}'::jsonb",
)

_DROP_LEGACY_SQL = (
    "ALTER TABLE cp_semantic_model DROP COLUMN config",
    "ALTER TABLE cp_semantic_table DROP COLUMN physical_schema",
    "ALTER TABLE cp_semantic_table DROP COLUMN config",
    "ALTER TABLE cp_semantic_column DROP COLUMN is_dimension",
    "ALTER TABLE cp_semantic_column DROP COLUMN is_measure",
    "ALTER TABLE cp_semantic_column DROP COLUMN config",
    "ALTER TABLE cp_metric DROP COLUMN format",
    "ALTER TABLE cp_metric DROP COLUMN unit",
    "ALTER TABLE cp_metric DROP COLUMN config",
)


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
            "INSERT INTO cp_user "
            "(id, tenant_id, email, username, display_name, password_hash, status, is_superuser) "
            "VALUES ($1, $2, 'admin@example.com', 'admin', 'Admin', 'not-used', 'active', true)",
            USER_ID,
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_semantic_model "
            "(id, tenant_id, datasource_id, name, description, version, status, config) "
            "VALUES ($1, $2, $3, 'legacy_model', 'legacy', 1, 'draft', '{}'::jsonb)",
            MODEL_ID,
            TENANT_ID,
            DATASOURCE_ID,
        )
        await conn.execute(
            "INSERT INTO cp_semantic_model "
            "(id, tenant_id, datasource_id, name, description, version, status, config) "
            "VALUES ($1, $2, $3, 'config_model', 'config', 1, 'draft', "
            '\'{"schema_name": "cfg_schema"}\'::jsonb)',
            MODEL_CONFIG_ID,
            TENANT_ID,
            DATASOURCE_ID,
        )
        await conn.execute(
            "INSERT INTO cp_semantic_table "
            "(id, tenant_id, semantic_model_id, name, physical_table, description, "
            "physical_schema, config) "
            "VALUES ($1, $2, $3, '订单', 'orders', 'order facts', 'silver', '{}'::jsonb)",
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
            "(id, tenant_id, semantic_model_id, code, name, expression, status, "
            "format, unit, config) "
            "VALUES ($1, $2, $3, 'gmv', 'GMV', 'orders.amount', 'draft', "
            "'currency', 'CNY', '{}'::jsonb)",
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
        # Legacy 0002 metrics could carry statuses outside the M1 enum; 0007
        # must normalise them before adding its CHECK constraint.
        await conn.execute(
            "INSERT INTO cp_metric "
            "(id, tenant_id, semantic_model_id, code, name, expression, status) "
            "VALUES ($1, $2, $3, 'legacy_active', 'Legacy Active', 'orders.amount', 'active')",
            ACTIVE_METRIC_ID,
            TENANT_ID,
            MODEL_ID,
        )
        await conn.execute(
            "INSERT INTO cp_metric "
            "(id, tenant_id, semantic_model_id, code, name, expression, status) "
            "VALUES ($1, $2, $3, 'legacy_archived', 'Legacy Archived', "
            "'orders.amount', 'archived')",
            ARCHIVED_METRIC_ID,
            TENANT_ID,
            MODEL_ID,
        )
    finally:
        await conn.close()


async def _exec_legacy_ddl(statements: tuple[str, ...]) -> None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        for statement in statements:
            await conn.execute(statement)
    finally:
        await conn.close()


async def _create_replay_models() -> dict[str, uuid.UUID]:
    models = {key: uuid.uuid4() for key in ("before_yaml", "before_csv", "after_yaml", "after_csv")}
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        for key, model_id in models.items():
            await conn.execute(
                "INSERT INTO cp_semantic_model "
                "(id, tenant_id, datasource_id, name, description, dialect, version, status) "
                "VALUES ($1, $2, $3, $4, 'replay', 'pg', 1, 'draft')",
                model_id,
                TENANT_ID,
                DATASOURCE_ID,
                f"replay_{key}",
            )
    finally:
        await conn.close()
    return models


def _yaml_payload(model_name: str) -> ImportRequest:
    content = (FIXTURES / "semantic.yaml").read_text(encoding="utf-8")
    content = content.replace("__DATASOURCE_CODE__", "legacy_pg")
    content = content.replace("name: sales_orders", f"name: {model_name}")
    return ImportRequest(format="yaml", content=content, dry_run=False)


def _csv_payload() -> ImportRequest:
    return ImportRequest(
        format="csv",
        tables=(FIXTURES / "tables.csv").read_text(encoding="utf-8-sig"),
        columns=(FIXTURES / "columns.csv").read_text(encoding="utf-8-sig"),
        metrics=(FIXTURES / "metrics.csv").read_text(encoding="utf-8-sig"),
        dry_run=False,
    )


def _outcome(response: Any) -> dict[str, Any]:
    return {
        "applied": response.applied,
        "created": sorted((item.kind, item.key) for item in response.created),
        # The YAML document also renames the target model; model names differ
        # per replay so that both imports can coexist in one database.
        "updated": sorted(
            (item.kind, item.key) for item in response.updated if item.kind != "model"
        ),
        "unchanged": sorted(response.unchanged),
        "errors": [item.model_dump() for item in response.errors],
    }


async def _replay(model_id: uuid.UUID, payload: ImportRequest) -> dict[str, Any]:
    engine = create_async_engine(MIGRATION_DB_URL)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            model = await session.get(SemanticModel, model_id)
            assert model is not None
            response = await import_semantic(session, TENANT_ID, model, payload)
    finally:
        await engine.dispose()
    return {"outcome": _outcome(response), "rows": await _semantic_rows(model_id)}


async def _semantic_rows(model_id: uuid.UUID) -> dict[str, Any]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        tables = await conn.fetch(
            "SELECT table_name, business_name, comment, grain, pk_columns, is_visible, "
            "tenant_filter_column FROM cp_semantic_table "
            "WHERE model_id=$1 ORDER BY table_name",
            model_id,
        )
        columns = await conn.fetch(
            "SELECT t.table_name, c.column_name, c.data_type, c.business_name, "
            "c.description, c.semantic_type, c.is_filterable, c.pii_level, c.mask_rule, "
            "c.enum_values, c.synonyms FROM cp_semantic_column AS c "
            "JOIN cp_semantic_table AS t ON t.id = c.table_id "
            "WHERE t.model_id=$1 ORDER BY t.table_name, c.column_name",
            model_id,
        )
        metrics = await conn.fetch(
            "SELECT code, name, expression_sql, aggregation, time_column, format_config, "
            "synonyms, calibre_note, status, owner_id FROM cp_metric "
            "WHERE model_id=$1 ORDER BY code",
            model_id,
        )
        dimensions = await conn.fetch(
            "SELECT m.code, t.table_name, c.column_name, d.is_default "
            "FROM cp_metric_dimension AS d "
            "JOIN cp_metric AS m ON m.id = d.metric_id "
            "JOIN cp_semantic_column AS c ON c.id = d.column_id "
            "JOIN cp_semantic_table AS t ON t.id = c.table_id "
            "WHERE m.model_id=$1 ORDER BY m.code, t.table_name, c.column_name",
            model_id,
        )
        return {
            "tables": [dict(row) for row in tables],
            "columns": [
                {**dict(row), "enum_values": json.loads(row["enum_values"])} for row in columns
            ],
            "metrics": [
                {**dict(row), "format_config": json.loads(row["format_config"])} for row in metrics
            ],
            "dimensions": [dict(row) for row in dimensions],
        }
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

        config_model = await conn.fetchrow(
            "SELECT schema_name FROM cp_semantic_model WHERE id=$1", MODEL_CONFIG_ID
        )
        assert config_model is not None
        assert config_model["schema_name"] == "cfg_schema"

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
        assert json.loads(metric["format_config"]) == {"legacy_format": "currency", "unit": "CNY"}

        statuses = {
            row["id"]: row["status"]
            for row in await conn.fetch(
                "SELECT id, status FROM cp_metric WHERE id = ANY($1::uuid[])",
                [ACTIVE_METRIC_ID, ARCHIVED_METRIC_ID],
            )
        }
        assert statuses[ACTIVE_METRIC_ID] == "approved"
        assert statuses[ARCHIVED_METRIC_ID] == "deprecated"

        for table_name, legacy_columns in LEGACY_COLUMNS.items():
            rows = await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name=$1",
                table_name,
            )
            assert legacy_columns.isdisjoint({row["column_name"] for row in rows})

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
        model = await conn.fetchrow("SELECT config FROM cp_semantic_model WHERE id=$1", MODEL_ID)
        table = await conn.fetchrow(
            "SELECT physical_table, name, physical_schema, config "
            "FROM cp_semantic_table WHERE id=$1",
            TABLE_ID,
        )
        column = await conn.fetchrow(
            "SELECT physical_column, name, is_dimension, is_measure, config "
            "FROM cp_semantic_column WHERE id=$1",
            COLUMN_ID,
        )
        metric = await conn.fetchrow(
            "SELECT expression, format, unit, config FROM cp_metric WHERE id=$1", METRIC_ID
        )
        assert model is not None and table is not None
        assert column is not None and metric is not None
        return {
            "model_config": model["config"],
            "physical_table": table["physical_table"],
            "table_name": table["name"],
            "physical_schema": table["physical_schema"],
            "table_config": table["config"],
            "physical_column": column["physical_column"],
            "column_name": column["name"],
            "is_dimension": column["is_dimension"],
            "is_measure": column["is_measure"],
            "column_config": column["config"],
            "expression": metric["expression"],
            "format": metric["format"],
            "unit": metric["unit"],
            "metric_config": metric["config"],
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
        # Structure is restored; the dropped legacy payloads are not recovered.
        assert legacy["model_config"] == "{}"
        assert legacy["physical_schema"] is None
        assert legacy["table_config"] == "{}"
        assert legacy["is_dimension"] is False
        assert legacy["is_measure"] is False
        assert legacy["column_config"] == "{}"
        assert legacy["format"] is None
        assert legacy["unit"] is None
        assert legacy["metric_config"] == "{}"
    finally:
        asyncio.run(_drop_database())


def test_0007_import_replay_is_identical_without_legacy_columns() -> None:
    """The same YAML/CSV fixtures import the same rows before and after cleanup.

    The pre-cleanup state is reconstructed by re-adding the legacy columns that
    0007 drops, so both imports run against the exact same M1 model code.
    """
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "0006")
        asyncio.run(_seed_legacy_semantic())
        _run_alembic("upgrade", "head")

        asyncio.run(_exec_legacy_ddl(_ADD_LEGACY_SQL))
        models = asyncio.run(_create_replay_models())
        before = {
            "yaml": asyncio.run(_replay(models["before_yaml"], _yaml_payload("sales_before"))),
            "csv": asyncio.run(_replay(models["before_csv"], _csv_payload())),
        }

        asyncio.run(_exec_legacy_ddl(_DROP_LEGACY_SQL))
        after = {
            "yaml": asyncio.run(_replay(models["after_yaml"], _yaml_payload("sales_after"))),
            "csv": asyncio.run(_replay(models["after_csv"], _csv_payload())),
        }

        assert after["yaml"]["outcome"] == before["yaml"]["outcome"]
        assert after["yaml"]["rows"] == before["yaml"]["rows"]
        assert after["csv"]["outcome"] == before["csv"]["outcome"]
        assert after["csv"]["rows"] == before["csv"]["rows"]
        assert before["yaml"]["outcome"]["errors"] == []
        assert before["csv"]["outcome"]["errors"] == []
        assert before["yaml"]["rows"]["tables"]
        assert before["csv"]["rows"]["metrics"]
    finally:
        asyncio.run(_drop_database())
