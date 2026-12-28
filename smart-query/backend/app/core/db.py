"""Async database engine / session plumbing (SQLAlchemy 2.0)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, cast

from sqlalchemy import MetaData, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from starlette.requests import Request

from app.core.config import Settings

# Deterministic constraint names keep Alembic autogenerate diffs empty and make
# migrations replayable on every database.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


SessionFactory = async_sessionmaker[AsyncSession]


def db_pool_settings(settings: Settings, service_name: str) -> tuple[int, int]:
    """Return ``(pool_size, max_overflow)`` for one ASGI service."""
    if service_name == "admin-svc":
        return settings.admin_db_pool_size, settings.admin_db_max_overflow
    return settings.query_db_pool_size, settings.query_db_max_overflow


def create_engine(settings: Settings, *, service_name: str) -> AsyncEngine:
    pool_size, max_overflow = db_pool_settings(settings, service_name)
    kwargs: dict[str, Any] = {
        "echo": settings.database_echo,
        "pool_pre_ping": True,
        "pool_size": pool_size,
        "max_overflow": max_overflow,
        "pool_timeout": settings.db_pool_timeout_seconds,
    }
    return create_async_engine(settings.database_url, **kwargs)


def create_session_factory(engine: AsyncEngine) -> SessionFactory:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


def pool_usage(engine: AsyncEngine, settings: Settings, service_name: str) -> dict[str, Any]:
    """Snapshot of the SQLAlchemy pool for ``/healthz``.

    ``waiting`` is read from asyncio.Queue's internal getter deque: SQLAlchemy
    2.0 does not expose waiters publicly, but operations teams need to see the
    queue building before it turns into ``SMQ-SYS-001`` timeouts.
    """
    pool = engine.pool
    # Engine is pool-backed (AsyncAdaptedQueuePool); Pool's base type omits
    # these methods, so view it as Any for the metrics probe.
    queue_pool = cast(Any, pool)
    configured_size, configured_overflow = db_pool_settings(settings, service_name)
    size = int(queue_pool.size())
    checked_out = int(queue_pool.checkedout())
    overflow = max(0, int(queue_pool.overflow()))
    waiting = 0
    queue = getattr(getattr(pool, "_pool", None), "_queue", None)
    getters = getattr(queue, "_getters", None)
    if getters is not None:
        waiting = len(getters)
    capacity = size + configured_overflow
    return {
        "size": size,
        "max_overflow": configured_overflow,
        "capacity": capacity,
        "checked_out": checked_out,
        "overflow": overflow,
        "waiting": waiting,
        "utilization": round(checked_out / capacity, 3) if capacity else 0.0,
        "pool_timeout_seconds": settings.db_pool_timeout_seconds,
        "configured_size": configured_size,
    }


async def ping_database(engine: AsyncEngine, *, timeout_seconds: float) -> bool:
    """Cheap liveness probe used by ``/healthz``; never raises."""
    import asyncio

    async def _probe() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        await asyncio.wait_for(_probe(), timeout=timeout_seconds)
    except Exception:
        return False
    return True


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: yield a request-scoped session from ``app.state``."""
    factory: SessionFactory = request.app.state.session_factory
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
