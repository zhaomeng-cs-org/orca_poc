"""Test fixtures: throwaway database + seeded RBAC users.

A dedicated PostgreSQL database is dropped/recreated on every test session so
runs are repeatable. Redis uses DB index 15 and is flushed at session start.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest
import redis.asyncio as redis_async
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.engine import make_url

BACKEND_DIR = Path(__file__).resolve().parents[1]

# Overridable so CI can point at another PostgreSQL/Redis. The test database is
# dropped and recreated on every run — never point this at a real database.
#
# Under ``pytest -n`` every xdist worker runs the session-scoped reset below. If
# they shared one database they would drop and recreate it out from under each
# other, so each worker gets its own database name and Redis logical DB. Without
# xdist the base names are used unchanged.
_XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER")
_BASE_TEST_DB_URL = os.environ.get(
    "SMQ_TEST_DATABASE_URL", "postgresql+asyncpg://smq:smq@localhost:5433/smq_test"
)
_test_url = make_url(_BASE_TEST_DB_URL)
_base_db_name = _test_url.database or "smq_test"
TEST_DB_NAME = f"{_base_db_name}_{_XDIST_WORKER}" if _XDIST_WORKER else _base_db_name
TEST_DB_URL = _test_url.set(database=TEST_DB_NAME).render_as_string(hide_password=False)
ADMIN_DSN = (
    _test_url.set(database="postgres")
    .render_as_string(hide_password=False)
    .replace("postgresql+asyncpg://", "postgresql://", 1)
)
# The datasource fixtures probe through the API, so they must point at the same
# server the suite is using (CI's service is on 5432, local dev on 5433). Parse
# it from the URL instead of assuming a port; a missing port means 5432.
TEST_DB_HOST = _test_url.host or "localhost"
TEST_DB_PORT = _test_url.port or 5432
TEST_DB_USER = _test_url.username or "smq"


def _per_worker_redis_url(url: str) -> str:
    """Give each xdist worker its own Redis logical DB so flushdb cannot race."""
    if not _XDIST_WORKER:
        return url
    worker_index = int(_XDIST_WORKER.removeprefix("gw"))
    parts = urlsplit(url)
    return urlunsplit(
        (parts.scheme, parts.netloc, f"/{1 + worker_index}", parts.query, parts.fragment)
    )


REDIS_URL = _per_worker_redis_url(os.environ.get("SMQ_TEST_REDIS_URL", "redis://localhost:6380/15"))

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "AdminPass123!"

os.environ.update(
    SMQ_ENVIRONMENT="test",
    SMQ_DATABASE_URL=TEST_DB_URL,
    SMQ_REDIS_URL=REDIS_URL,
    SMQ_JWT_SECRET="test-jwt-secret-0123456789abcdef0123456789",
    SMQ_LOG_JSON="false",
    SMQ_LOG_LEVEL="WARNING",
    SMQ_BOOTSTRAP_TENANT_CODE="default",
    SMQ_BOOTSTRAP_ADMIN_EMAIL=ADMIN_EMAIL,
    SMQ_BOOTSTRAP_ADMIN_PASSWORD=ADMIN_PASSWORD,
    SMQ_BOOTSTRAP_ON_STARTUP="true",
    SMQ_TURN_GENERATOR="mock",
    SMQ_TURN_CHART_LLM_SUGGESTION="false",
)

from app.core.config import get_settings  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models.rbac import Permission, Role, RolePermission, Tenant, User, UserRole  # noqa: E402

get_settings.cache_clear()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-mq",
        action="store_true",
        default=False,
        help="run live RocketMQ spike tests (needs the compose MQ stack)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-mq") or os.environ.get("SMQ_MQ_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="need --run-mq (or SMQ_MQ_TESTS=1) and the MQ stack")
    for item in items:
        if "mq" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _prepared_database() -> None:
    async def _reset_database() -> None:
        conn = await asyncpg.connect(ADMIN_DSN)
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)')
            await conn.execute(f'CREATE DATABASE "{TEST_DB_NAME}"')
        finally:
            await conn.close()

    asyncio.run(_reset_database())

    env = {**os.environ, "SMQ_DATABASE_URL": TEST_DB_URL}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    # Seed the default tenant + super-admin on every worker's fresh test DB so
    # data-plane (query-svc) tests can resolve the default tenant on their own.
    # query-svc starts with seed_on_startup=False, so without this each worker
    # only has a tenant if an admin_app-seeding test happens to run first under
    # the xdist schedule (F1/PR#16 isolation regression).
    async def _seed_default_tenant() -> None:
        from app.core.bootstrap import seed_defaults
        from app.core.config import get_settings
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine(TEST_DB_URL)
        session_factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        try:
            async with session_factory() as session:
                await seed_defaults(get_settings(), session)
        finally:
            await engine.dispose()

    asyncio.run(_seed_default_tenant())

    async def _flush_redis() -> None:
        client = redis_async.Redis.from_url(REDIS_URL, decode_responses=True)
        try:
            await client.flushdb()
        finally:
            await client.aclose()

    asyncio.run(_flush_redis())


@pytest.fixture(scope="session")
async def admin_app() -> AsyncIterator[FastAPI]:
    from app.admin.main import app

    async with LifespanManager(app):
        yield app


@pytest.fixture(scope="session")
async def query_app() -> AsyncIterator[FastAPI]:
    from app.query.main import app

    async with LifespanManager(app):
        yield app


@pytest.fixture
async def admin_client(admin_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=admin_app), base_url="http://admin.test"
    ) as client:
        yield client


@pytest.fixture
async def query_client(query_app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        transport=ASGITransport(app=query_app), base_url="http://query.test"
    ) as client:
        yield client


async def create_user(
    app: FastAPI,
    *,
    email: str,
    password: str,
    permission_codes: list[str] | None = None,
    with_role: bool = False,
) -> uuid.UUID:
    """Create (or fetch) a tenant user; optionally grant a demo role."""
    factory = app.state.session_factory
    async with factory() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.code == "default"))
        assert tenant is not None

        user = await session.scalar(
            select(User).where(User.tenant_id == tenant.id, User.email == email)
        )
        if user is None:
            user = User(
                tenant_id=tenant.id,
                email=email,
                username=email,
                display_name=email.split("@")[0],
                password_hash=hash_password(password),
            )
            session.add(user)
            await session.flush()

        if permission_codes:
            role_code = f"role_{email.split('@')[0]}"
            role = await session.scalar(
                select(Role).where(Role.tenant_id == tenant.id, Role.code == role_code)
            )
            if role is None:
                role = Role(tenant_id=tenant.id, code=role_code, name=role_code)
                session.add(role)
                await session.flush()
            for code in permission_codes:
                permission = await session.scalar(
                    select(Permission).where(
                        Permission.tenant_id == tenant.id, Permission.code == code
                    )
                )
                assert permission is not None
                exists = await session.scalar(
                    select(RolePermission).where(
                        RolePermission.role_id == role.id,
                        RolePermission.permission_id == permission.id,
                    )
                )
                if exists is None:
                    session.add(
                        RolePermission(
                            tenant_id=tenant.id,
                            role_id=role.id,
                            permission_id=permission.id,
                        )
                    )
            user_role = await session.scalar(
                select(UserRole).where(UserRole.user_id == user.id, UserRole.role_id == role.id)
            )
            if user_role is None:
                session.add(UserRole(tenant_id=tenant.id, user_id=user.id, role_id=role.id))

        if with_role:
            role = await session.scalar(
                select(Role).where(Role.tenant_id == tenant.id, Role.code == "super_admin")
            )
            assert role is not None
            user_role = await session.scalar(
                select(UserRole).where(UserRole.user_id == user.id, UserRole.role_id == role.id)
            )
            if user_role is None:
                session.add(UserRole(tenant_id=tenant.id, user_id=user.id, role_id=role.id))

        await session.commit()
        return user.id


async def login_tokens(
    client: AsyncClient,
    email: str,
    password: str,
    *,
    tenant_code: str | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {"username": email, "password": password}
    if tenant_code is not None:
        payload["tenant_code"] = tenant_code
    response = await client.post("/api/v1/admin/auth/login", json=payload, headers=headers or {})
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


async def login(client: AsyncClient, email: str, password: str) -> str:
    token = (await login_tokens(client, email, password))["access_token"]
    assert isinstance(token, str)
    return token


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def create_datasource(
    client: AsyncClient,
    token: str,
    *,
    code: str | None = None,
    dialect: str = "pg",
) -> dict[str, object]:
    """Register a datasource for semantic tests (no probe is performed).

    The address mirrors SMQ_TEST_DATABASE_URL, because release publishing runs a
    real read-only probe (gate_2) and must succeed wherever the suite runs. The
    database is this worker's test database, which the session fixture creates.
    """
    suffix = uuid.uuid4().hex[:8]
    payload = {
        "code": code or f"ds_{suffix}",
        "name": f"datasource {suffix}",
        "dialect": dialect,
        "host": TEST_DB_HOST,
        "port": TEST_DB_PORT if dialect == "pg" else 9030,
        "database_name": TEST_DB_NAME,
        "username": TEST_DB_USER,
        "secret_ref": "env:SMQ_TEST_SEMANTIC_SECRET",
    }
    response = await client.post(
        "/api/v1/admin/datasources", json=payload, headers=auth_header(token)
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


@pytest.fixture
async def semantic_datasource(admin_client: AsyncClient, admin_token: str) -> dict[str, object]:
    return await create_datasource(admin_client, admin_token)


LIMITED_EMAIL = "limited@example.com"
LIMITED_PASSWORD = "LimitedPass123!"
VIEWER_EMAIL = "viewer@example.com"
VIEWER_PASSWORD = "ViewerPass123!"


@pytest.fixture
async def admin_token(admin_client: AsyncClient) -> str:
    return await login(admin_client, ADMIN_EMAIL, ADMIN_PASSWORD)


@pytest.fixture
async def limited_token(admin_client: AsyncClient, admin_app: FastAPI) -> str:
    await create_user(admin_app, email=LIMITED_EMAIL, password=LIMITED_PASSWORD)
    return await login(admin_client, LIMITED_EMAIL, LIMITED_PASSWORD)


@pytest.fixture
async def viewer_user_id(admin_app: FastAPI) -> uuid.UUID:
    return await create_user(
        admin_app,
        email=VIEWER_EMAIL,
        password=VIEWER_PASSWORD,
        permission_codes=["role:read"],
    )


@pytest.fixture
async def viewer_token(admin_client: AsyncClient, viewer_user_id: uuid.UUID) -> str:
    return await login(admin_client, VIEWER_EMAIL, VIEWER_PASSWORD)
