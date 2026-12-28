"""Build an adapter for a datasource target, resolving its secret reference."""

from __future__ import annotations

from app.core.config import Settings
from app.datasources.base import DatasourceAdapter, DatasourceTarget
from app.datasources.doris import DorisAdapter
from app.datasources.pg import PgAdapter
from app.datasources.secret import SecretResolver

SUPPORTED_DIALECTS = ("pg", "doris")


def create_adapter(
    target: DatasourceTarget,
    settings: Settings,
    resolver: SecretResolver | None = None,
) -> DatasourceAdapter:
    """Resolve credentials then instantiate the dialect-specific adapter.

    A missing/unreadable secret raises ``SMQ-DS-004`` before any connection is
    attempted; unsupported dialects are rejected by the API schema.
    """
    secret = (resolver or SecretResolver()).resolve(target.secret_ref)
    if target.dialect == "pg":
        return PgAdapter(target, secret, settings)
    if target.dialect == "doris":
        return DorisAdapter(target, secret, settings)
    raise ValueError(f"Unsupported datasource dialect: {target.dialect}")


__all__ = ["SUPPORTED_DIALECTS", "create_adapter"]
