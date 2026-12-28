"""Alembic environment (async SQLAlchemy 2.0).

``SMQ_ALEMBIC_MODELS`` limits autogenerate to one layer at a time while the
layered revisions are authored (``rbac`` / ``semantic`` / ``query``, cumulative).
Normal ``upgrade``/``check`` runs use the complete metadata.
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig
from typing import Any

from alembic import context
from app.core.config import get_settings
from app.core.db import NAMING_CONVENTION, Base
from app.models import *  # noqa: F403  (registers every table on Base.metadata)
from sqlalchemy import MetaData, pool
from sqlalchemy.ext.asyncio import async_engine_from_config

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

settings = get_settings()
config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))

MODEL_GROUPS: dict[str, set[str]] = {
    "rbac": {
        "cp_tenant",
        "cp_user",
        "cp_role",
        "cp_permission",
        "cp_role_permission",
        "cp_user_role",
    },
    "semantic": {
        "cp_datasource",
        "cp_semantic_model",
        "cp_semantic_table",
        "cp_semantic_column",
        "cp_metric",
        "cp_metric_lineage",
        "cp_synonym",
        "cp_agent_config",
        "cp_prompt_template",
        "cp_eval_set",
        "cp_eval_case",
        "cp_release",
        "cp_release_target",
    },
    "query": {
        "cp_quota_policy",
        "dp_query_session",
        "dp_query_turn",
        "dp_query_sql",
        "dp_query_feedback",
        "dp_audit_query_log",
        "dp_quota_usage",
    },
}


def _target_metadata() -> MetaData:
    raw = os.environ.get("SMQ_ALEMBIC_MODELS", "").strip()
    if not raw:
        return Base.metadata
    wanted: set[str] = set()
    for group in raw.split(","):
        wanted |= MODEL_GROUPS[group.strip()]
    meta = MetaData(naming_convention=NAMING_CONVENTION)
    for table_name in sorted(wanted):
        Base.metadata.tables[table_name].to_metadata(meta)
    return meta


target_metadata = _target_metadata()


def _configure(**kwargs: Any) -> None:
    context.configure(
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        include_schemas=False,
        **kwargs,
    )


def run_migrations_offline() -> None:
    _configure(
        url=settings.database_url,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Any) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
