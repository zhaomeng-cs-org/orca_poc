"""Adapter contract shared by the PostgreSQL and Doris datasource backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings


@dataclass(frozen=True, slots=True)
class DatasourceTarget:
    """Non-secret connection coordinates (credentials live in a SecretRef)."""

    dialect: str
    host: str
    port: int
    database_name: str
    username: str
    secret_ref: str
    schema_name: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedSecret:
    username: str
    password: str

    def __repr__(self) -> str:  # never leak the password through repr/logs
        return f"ResolvedSecret(username={self.username!r}, password=***)"


@dataclass(frozen=True, slots=True)
class ReadonlyProbe:
    select_ok: bool
    write_rejected: bool
    # Doris derives read-only from the account's granted privileges (SHOW
    # GRANTS) instead of a transaction flag, so tx_readonly is PG-only and
    # grants_ok is Doris-only. They default to None (= not applicable) so the
    # ok() short-circuit never treats an unimplemented axis as a pass.
    grants_ok: bool | None = None
    tx_readonly: bool | None = None
    grant_reason: str | None = None

    @property
    def ok(self) -> bool:
        grants_ok = True if self.grants_ok is None else self.grants_ok
        tx_readonly = True if self.tx_readonly is None else self.tx_readonly
        return self.select_ok and self.write_rejected and grants_ok and tx_readonly

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "select_ok": self.select_ok,
            "write_rejected": self.write_rejected,
            "tx_readonly": self.tx_readonly,
        }
        if self.grants_ok is not None:
            result["grants_ok"] = self.grants_ok
        if self.grant_reason is not None:
            result["grant_reason"] = self.grant_reason
        return result


@dataclass(frozen=True, slots=True)
class ProbeResult:
    ok: bool
    latency_ms: float
    server_version: str
    probe: ReadonlyProbe

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "latency_ms": self.latency_ms,
            "server_version": self.server_version,
            "probe": self.probe.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class SelectResult:
    columns: list[str]
    rows: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False

    @property
    def row_count(self) -> int:
        return len(self.rows)


def clamp_row_limit(settings: Settings, requested: int | None) -> int:
    """Default 200, hard cap 5000; values above the cap are clamped, not rejected."""
    limit = settings.datasource_row_limit_default if requested is None else requested
    if limit < 1:
        return 1
    return min(limit, settings.datasource_row_limit_max)


def row_limit_probe_sql(dialect: str, row_limit_max: int) -> str:
    """Fixed, bounded, read-only SQL that yields >= row_limit_max+1 rows.

    Used by the verify smoke to prove LIMIT truncation on a live target. It is a
    literal with no user input and touches no user tables. 4.1.5 supports the
    ``numbers`` table function; PostgreSQL uses generate_series.
    """
    target = row_limit_max + 1
    if dialect == "pg":
        return f"SELECT n FROM generate_series(1, {target}) AS g(n)"  # noqa: S608
    return f'SELECT number AS n FROM numbers("number" = "{target}")'  # noqa: S608


class DatasourceAdapter(ABC):
    """Connection-pool lifecycle plus read-only probing and bounded SELECTs."""

    def __init__(self, target: DatasourceTarget, secret: ResolvedSecret, settings: Settings):
        self.target = target
        self._secret = secret
        self.settings = settings

    @abstractmethod
    async def connect(self) -> None:
        """Create the pool lazily; idempotent."""

    @abstractmethod
    async def ping(self) -> float:
        """Run ``SELECT 1`` and return the latency in milliseconds."""

    @abstractmethod
    async def server_version(self) -> str:
        """Return the server version string."""

    @abstractmethod
    async def probe_readonly(self) -> ProbeResult:
        """Prove a SELECT works and that writes are rejected by a read-only tx."""

    @abstractmethod
    async def run_select(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        row_limit: int | None = None,
    ) -> SelectResult:
        """Execute a SELECT inside a read-only transaction with a hard row cap."""

    @abstractmethod
    async def close(self) -> None:
        """Close the pool; safe to call more than once."""

    async def __aenter__(self) -> DatasourceAdapter:
        await self.connect()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()
