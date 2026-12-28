"""0008: release/quota/audit/agent schema reshape is replayable."""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig0008"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

TENANT_ID = uuid.UUID("12121212-1212-1212-1212-121212121212")
RELEASE_ID = uuid.UUID("13131313-1313-1313-1313-131313131313")
QUOTA_ID = uuid.UUID("14141414-1414-1414-1414-141414141414")
AGENT_ID = uuid.UUID("15151515-1515-1515-1515-151515151515")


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


def _run_alembic_failing(*args: str) -> str:
    env = {**os.environ, "SMQ_DATABASE_URL": MIGRATION_DB_URL}
    result = subprocess.run(  # noqa: S603 - fixed argv, not user input
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode != 0, result.stdout
    return f"{result.stdout}\n{result.stderr}"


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


async def _seed_0007_rows() -> None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute(
            "INSERT INTO cp_tenant (id, code, name) VALUES ($1, 'legacy8', 'Legacy 8')",
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_release "
            "(id, tenant_id, release_id, version, status, description, content, checksum) "
            "VALUES ($1, $2, $3, '7', 'draft', 'legacy', '{\"metrics\": []}'::jsonb, NULL)",
            uuid.uuid4(),
            TENANT_ID,
            RELEASE_ID,
        )
        await conn.execute(
            "INSERT INTO cp_quota_policy "
            "(id, tenant_id, name, scope_type, scope_id, period, max_queries, max_tokens, enabled) "
            "VALUES ($1, $2, 'legacy quota', 'tenant', NULL, 'month', 10, 5000, true)",
            QUOTA_ID,
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_agent_config "
            "(id, tenant_id, name, llm_model, status) "
            "VALUES ($1, $2, 'legacy agent', 'openai/gpt-4o-mini', 'active')",
            AGENT_ID,
            TENANT_ID,
        )
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def migrated_0008_database() -> Iterator[str]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "0007")
        asyncio.run(_seed_0007_rows())
        _run_alembic("upgrade", "head")
        _run_alembic("check")
        yield MIGRATION_DSN
    finally:
        asyncio.run(_drop_database())


async def test_0008_reshapes_and_preserves_legacy_rows(
    migrated_0008_database: str,
) -> None:
    conn = await asyncpg.connect(migrated_0008_database)
    try:
        release = await conn.fetchrow(
            "SELECT version, snapshot, snapshot_hash, semantic_version, agent_version, "
            "prompt_version, status, published_at, published_by "
            "FROM cp_release WHERE release_id=$1",
            RELEASE_ID,
        )
        assert release is not None
        assert release["version"] == 7
        assert release["snapshot"] == '{"metrics": []}'
        assert release["snapshot_hash"] == "0" * 64
        assert release["semantic_version"] == 0
        assert release["agent_version"] == 0
        assert release["prompt_version"] == 0
        assert release["status"] == "draft"
        assert release["published_at"] is None
        assert release["published_by"] is None

        quota = await conn.fetchrow(
            "SELECT subject_type, subject_key, period, max_queries, max_llm_tokens, "
            "max_rows, max_runtime_ms, is_active FROM cp_quota_policy WHERE id=$1",
            QUOTA_ID,
        )
        assert quota is not None
        assert quota["subject_type"] == "tenant"
        assert quota["subject_key"] == str(TENANT_ID)
        assert quota["period"] == "month"
        assert quota["max_queries"] == 10
        assert quota["max_llm_tokens"] == 5000
        assert quota["max_rows"] is None
        assert quota["max_runtime_ms"] is None
        assert quota["is_active"] is True

        agent = await conn.fetchrow(
            "SELECT version, status FROM cp_agent_config WHERE id=$1", AGENT_ID
        )
        assert agent is not None
        assert agent["version"] == 1
        assert agent["status"] == "active"

        columns = {
            row["column_name"]
            for row in await conn.fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name='dp_audit_query_log'"
            )
        }
        assert "status" in columns

        indexes = {
            row["indexname"]
            for row in await conn.fetch(
                "SELECT indexname FROM pg_indexes WHERE tablename='cp_release_activation'"
            )
        }
        assert "uq_cp_release_activation_current" in indexes
    finally:
        await conn.close()


async def _legacy_columns() -> tuple[set[str], set[str], set[str], set[str]]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:

        async def columns(table: str) -> set[str]:
            rows = await conn.fetch(
                "SELECT column_name FROM information_schema.columns WHERE table_name=$1",
                table,
            )
            return {row["column_name"] for row in rows}

        return (
            await columns("cp_release"),
            await columns("cp_quota_policy"),
            await columns("cp_agent_config"),
            await columns("dp_audit_query_log"),
        )
    finally:
        await conn.close()


async def _seed_head_rows(*, with_role: bool) -> None:
    """Seed M1-only rows: tenant quota, two agent versions, optionally a role
    quota policy (which the legacy schema cannot represent)."""
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute(
            "INSERT INTO cp_tenant (id, code, name) VALUES ($1, 'legacy8b', 'Legacy 8b')",
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_quota_policy "
            "(id, tenant_id, subject_type, subject_key, scope_id, period, max_queries) "
            "VALUES ($1, $2, 'tenant', $3, $4, 'month', 10)",
            uuid.uuid4(),
            TENANT_ID,
            str(TENANT_ID),
            TENANT_ID,
        )
        if with_role:
            await conn.execute(
                "INSERT INTO cp_quota_policy "
                "(id, tenant_id, subject_type, subject_key, scope_id, period, max_queries) "
                "VALUES ($1, $2, 'role', 'analyst', NULL, 'month', 3)",
                QUOTA_ID,
                TENANT_ID,
            )
        await conn.execute(
            "INSERT INTO cp_agent_config "
            "(id, tenant_id, name, llm_model, status, version) "
            "VALUES ($1, $2, 'multi agent', 'openai/gpt-4o-mini', 'draft', 1)",
            AGENT_ID,
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_agent_config "
            "(id, tenant_id, name, llm_model, status, version) "
            "VALUES ($1, $2, 'multi agent', 'openai/gpt-4o-mini', 'active', 2)",
            uuid.uuid4(),
            TENANT_ID,
        )
    finally:
        await conn.close()


async def _rows_after_downgrade() -> dict[str, object]:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        quota = await conn.fetch(
            "SELECT scope_type, scope_id, max_queries FROM cp_quota_policy ORDER BY scope_type"
        )
        agents = await conn.fetch(
            "SELECT name, status FROM cp_agent_config WHERE name='multi agent'"
        )
        return {
            "quota": [dict(row) for row in quota],
            "agents": [dict(row) for row in agents],
        }
    finally:
        await conn.close()


def test_0008_downgrade_handles_multi_version_agents() -> None:
    """>1 agent versions must not break downgrade, and the surviving version
    number must survive the downgrade/upgrade round trip."""
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "head")
        asyncio.run(_seed_head_rows(with_role=False))
        _run_alembic("downgrade", "0007")

        rows = asyncio.run(_rows_after_downgrade())
        quota = rows["quota"]
        agents = rows["agents"]
        assert isinstance(quota, list) and isinstance(agents, list)
        # Tenant rows keep their uuid scope across the legacy shape.
        assert len(quota) == 1
        assert quota[0]["scope_type"] == "tenant"
        assert quota[0]["scope_id"] == TENANT_ID
        assert quota[0]["max_queries"] == 10
        # Dedupe keeps the newest version and the legacy unique key is restored.
        assert len(agents) == 1
        assert agents[0]["status"] == "active"

        _run_alembic("upgrade", "head")
        _run_alembic("check")
        # The surviving version number is preserved, not reset to 1.
        assert asyncio.run(_agent_version("multi agent")) == 2
    finally:
        asyncio.run(_drop_database())


def test_0008_downgrade_refuses_when_role_quotas_exist() -> None:
    """Role quota rows are not silently dropped; downgrade refuses."""
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "head")
        asyncio.run(_seed_head_rows(with_role=True))

        output = _run_alembic_failing("downgrade", "0007")
        assert "role quota policy" in output

        # Nothing was mutated: the M1 schema and role row are intact.
        assert asyncio.run(_role_quota_count()) == 1
        conn = asyncio.run(_column_exists("cp_quota_policy", "subject_key"))
        assert conn is True

        # After the operator removes the role policy, downgrade proceeds.
        asyncio.run(_delete_role_quotas())
        _run_alembic("downgrade", "0007")
        # The legacy shape remains with only the tenant policy.
        assert asyncio.run(_legacy_tenant_quota_count()) == 1
    finally:
        asyncio.run(_drop_database())


async def _agent_version(name: str) -> int:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        value = await conn.fetchval("SELECT version FROM cp_agent_config WHERE name=$1", name)
        return int(value)
    finally:
        await conn.close()


async def _role_quota_count() -> int:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        value = await conn.fetchval(
            "SELECT count(*) FROM cp_quota_policy WHERE subject_type='role'"
        )
        return int(value)
    finally:
        await conn.close()


async def _delete_role_quotas() -> None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute("DELETE FROM cp_quota_policy WHERE subject_type='role'")
    finally:
        await conn.close()


async def _legacy_tenant_quota_count() -> int:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        value = await conn.fetchval(
            "SELECT count(*) FROM cp_quota_policy WHERE scope_type='tenant'"
        )
        return int(value)
    finally:
        await conn.close()


async def _column_exists(table: str, column: str) -> bool:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        value = await conn.fetchval(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name=$1 AND column_name=$2",
            table,
            column,
        )
        return bool(value)
    finally:
        await conn.close()


def test_0008_downgrade_and_reupgrade() -> None:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("upgrade", "0007")
        asyncio.run(_seed_0007_rows())
        _run_alembic("upgrade", "head")
        _run_alembic("downgrade", "0007")
        release, quota, agent, audit = asyncio.run(_legacy_columns())
        assert {"content", "checksum", "released_at", "created_by"} <= release
        assert {"name", "scope_type", "scope_id", "max_tokens", "enabled", "max_cost"} <= quota
        assert "version" not in agent
        assert "status" not in audit

        _run_alembic("upgrade", "head")
        _run_alembic("check")
        release, quota, agent, audit = asyncio.run(_legacy_columns())
        assert {"snapshot", "snapshot_hash", "published_at", "published_by"} <= release
        assert {"subject_type", "subject_key", "max_llm_tokens", "is_active"} <= quota
        assert "version" in agent
        assert "status" in audit
    finally:
        asyncio.run(_drop_database())
