"""0004 data migration: legacy grants survive the permission-code rename.

Runs against a throwaway database built at revision 0003, seeded with the
legacy catalogue and role links, then upgraded to head. This is the regression
test for "no manual re-grant in M1": a user holding ``cp:permission:read`` must
end up with ``role:read``, and ``dp:query:*`` grants must map to
``query:run`` / ``session:read:self`` without duplicate links.
"""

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

MIGRATION_DB_NAME = f"{TEST_DB_NAME}_mig"
_migration_url = make_url(TEST_DB_URL).set(database=MIGRATION_DB_NAME)
MIGRATION_DB_URL = _migration_url.render_as_string(hide_password=False)
MIGRATION_DSN = MIGRATION_DB_URL.replace("postgresql+asyncpg://", "postgresql://", 1)

TENANT_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
USER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
ROLE_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")

# code -> permission id (legacy catalogue rows linked to ROLE_ID)
LEGACY_PERMISSIONS = {
    "cp:role:read": "aaaaaaaa-0000-0000-0000-000000000001",
    "cp:permission:read": "aaaaaaaa-0000-0000-0000-000000000002",
    "dp:query:execute": "aaaaaaaa-0000-0000-0000-000000000003",
    "dp:query:read": "aaaaaaaa-0000-0000-0000-000000000004",
    "cp:eval:read": "aaaaaaaa-0000-0000-0000-000000000005",
    "cp:eval:write": "aaaaaaaa-0000-0000-0000-000000000006",
    "cp:tenant:read": "aaaaaaaa-0000-0000-0000-000000000007",
    "cp:tenant:write": "aaaaaaaa-0000-0000-0000-000000000008",
    "dp:feedback:write": "aaaaaaaa-0000-0000-0000-000000000009",
}

ORPHAN_CODES = (
    "cp:tenant:read",
    "cp:tenant:write",
    "cp:eval:read",
    "cp:eval:write",
    "dp:feedback:write",
)

EXPECTED_GRANTS = {"role:read", "query:run", "session:read:self"}


def _run_alembic(target: str) -> None:
    env = {**os.environ, "SMQ_DATABASE_URL": MIGRATION_DB_URL}
    subprocess.run(  # noqa: S603 - fixed argv, not user input
        [sys.executable, "-m", "alembic", "upgrade", target],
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


async def _seed_legacy_rows() -> None:
    conn = await asyncpg.connect(MIGRATION_DSN)
    try:
        await conn.execute(
            "INSERT INTO cp_tenant (id, code, name) VALUES ($1, 'legacy', 'Legacy Tenant')",
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_user (id, tenant_id, email, display_name, password_hash) "
            "VALUES ($1, $2, 'legacy@example.com', 'Legacy User', 'x')",
            USER_ID,
            TENANT_ID,
        )
        await conn.execute(
            "INSERT INTO cp_role (id, tenant_id, code, name) "
            "VALUES ($1, $2, 'legacy_role', 'Legacy Role')",
            ROLE_ID,
            TENANT_ID,
        )
        for code, permission_id in LEGACY_PERMISSIONS.items():
            await conn.execute(
                "INSERT INTO cp_permission "
                "(id, tenant_id, code, name, resource_type, action) "
                "VALUES ($1, $2, $3, $4, 'legacy', 'read')",
                uuid.UUID(permission_id),
                TENANT_ID,
                code,
                code,
            )
            await conn.execute(
                "INSERT INTO cp_role_permission (id, tenant_id, role_id, permission_id) "
                "VALUES (gen_random_uuid(), $1, $2, $3)",
                TENANT_ID,
                ROLE_ID,
                permission_id,
            )
        await conn.execute(
            "INSERT INTO cp_user_role (id, tenant_id, user_id, role_id) "
            "VALUES (gen_random_uuid(), $1, $2, $3)",
            TENANT_ID,
            USER_ID,
            ROLE_ID,
        )
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def migrated_legacy_database() -> Iterator[str]:
    asyncio.run(_recreate_database())
    try:
        _run_alembic("0003")
        asyncio.run(_seed_legacy_rows())
        _run_alembic("head")
        yield MIGRATION_DSN
    finally:
        asyncio.run(_drop_database())


async def test_0004_preserves_legacy_grants_without_duplicates(
    migrated_legacy_database: str,
) -> None:
    conn = await asyncpg.connect(migrated_legacy_database)
    try:
        grants = await conn.fetch(
            "SELECT DISTINCT p.code FROM cp_permission p "
            "JOIN cp_role_permission rp ON rp.permission_id = p.id "
            "JOIN cp_user_role ur ON ur.role_id = rp.role_id "
            "WHERE ur.user_id = $1",
            USER_ID,
        )
        assert {row["code"] for row in grants} == EXPECTED_GRANTS

        # cp:role:read and cp:permission:read both collapse onto role:read;
        # the second merge must not create a duplicate link.
        role_read_links = await conn.fetchval(
            "SELECT count(*) FROM cp_role_permission rp "
            "JOIN cp_permission p ON p.id = rp.permission_id "
            "WHERE rp.role_id = $1 AND p.code = 'role:read'",
            ROLE_ID,
        )
        assert role_read_links == 1

        duplicates = await conn.fetchval(
            "SELECT count(*) FROM ("
            "  SELECT role_id, permission_id FROM cp_role_permission"
            "  GROUP BY role_id, permission_id HAVING count(*) > 1"
            ") dupes"
        )
        assert duplicates == 0

        orphans = await conn.fetchval(
            "SELECT count(*) FROM cp_permission WHERE code = ANY($1::text[])",
            list(ORPHAN_CODES),
        )
        assert orphans == 0

        prefixed = await conn.fetchval(
            "SELECT count(*) FROM cp_permission WHERE code LIKE 'cp:%' OR code LIKE 'dp:%'"
        )
        assert prefixed == 0

        tenant_catalogue = await conn.fetchval(
            "SELECT count(*) FROM cp_permission WHERE tenant_id = $1",
            TENANT_ID,
        )
        assert tenant_catalogue == 26
    finally:
        await conn.close()
