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
    tx_readonly: bool

    @property
    def ok(self) -> bool:
        return self.select_ok and self.write_rejected and self.tx_readonly

    def as_dict(self) -> dict[str, bool]:
        return {
            "select_ok": self.select_ok,
            "write_rejected": self.write_rejected,
            "tx_readonly": self.tx_readonly,
        }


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
