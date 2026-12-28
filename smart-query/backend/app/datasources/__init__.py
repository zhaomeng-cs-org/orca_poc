"""Datasource adapters, secret resolution and the adapter registry."""

from app.datasources.base import (
    DatasourceAdapter,
    DatasourceTarget,
    ProbeResult,
    ReadonlyProbe,
    ResolvedSecret,
    SelectResult,
    clamp_row_limit,
)
from app.datasources.doris import DorisAdapter
from app.datasources.pg import PgAdapter
from app.datasources.registry import SUPPORTED_DIALECTS, create_adapter
from app.datasources.secret import SecretResolver

__all__ = [
    "SUPPORTED_DIALECTS",
    "DatasourceAdapter",
    "DatasourceTarget",
    "DorisAdapter",
    "PgAdapter",
    "ProbeResult",
    "ReadonlyProbe",
    "ResolvedSecret",
    "SecretResolver",
    "SelectResult",
    "clamp_row_limit",
    "create_adapter",
]
