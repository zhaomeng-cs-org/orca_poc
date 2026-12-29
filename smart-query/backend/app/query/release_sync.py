"""Data-plane release-version synchronisation (Tier A consumer + poll fallback).

Two paths keep the in-memory release version fresh:

1. **Event driven** — the pull consumer subscribes to ``cp.release.activated``
   and ``cp.semantic.changed`` and calls :meth:`ReleaseSyncService.handle_event`.
   The transport's Redis de-dupe already filters redeliveries; the cache is also
   version-aware so a replayed envelope with an unchanged version is a no-op.
2. **Poll fallback** — :data:`RELEASE_POLL_INTERVAL_SECONDS` is a hard constant,
   not a tunable setting. A broken MQ only costs at most that window of
   staleness; raising it lengthens that window.

The cache itself is intentionally process-local: each ASGI worker owns its own
copy, and every worker runs its own poller. Invalidation is a counter so tests
can prove an event did exactly one.

This module contains no business reads: ``release_snapshot`` still reads the
database per turn. The cache tracks *which* version the worker believes is
current so consumers and the poller can invalidate together.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.semantic import Release, ReleaseActivation
from app.mq.envelope import EventEnvelope
from app.mq.events import AGENT_ACTIVATED, RELEASE_ACTIVATED, SEMANTIC_CHANGED

logger = structlog.get_logger(__name__)

# Keep this a constant: a longer interval directly lengthens how stale the data
# plane may be when the event bus is down. 30s is the M3 contract.
RELEASE_POLL_INTERVAL_SECONDS = 30.0

RELEASE_EVENT_TYPES = frozenset({RELEASE_ACTIVATED, AGENT_ACTIVATED, SEMANTIC_CHANGED})


class ReleaseConfigCache:
    """Per-tenant release version plus an invalidation counter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._versions: dict[uuid.UUID, int] = {}
        self._invalidations: dict[uuid.UUID, int] = {}
        self._generations: dict[uuid.UUID, int] = {}

    def current_version(self, tenant_id: uuid.UUID) -> int | None:
        with self._lock:
            return self._versions.get(tenant_id)

    def invalidations(self, tenant_id: uuid.UUID) -> int:
        with self._lock:
            return self._invalidations.get(tenant_id, 0)

    def total_invalidations(self) -> int:
        with self._lock:
            return sum(self._invalidations.values())

    def apply(self, tenant_id: uuid.UUID, version: int | None) -> bool:
        """Record a version and invalidate; return True when it changed.

        A ``None`` version means "the semantic layer changed but there is no
        release version to compare" — it always invalidates so consumers re-read.
        """
        with self._lock:
            changed = version is None or self._versions.get(tenant_id) != version
            if version is not None:
                self._versions[tenant_id] = version
            if changed:
                self._invalidations[tenant_id] = self._invalidations.get(tenant_id, 0) + 1
                self._generations[tenant_id] = self._generations.get(tenant_id, 0) + 1
                logger.info(
                    "release_cache.invalidated",
                    tenant_id=str(tenant_id),
                    version=version,
                    generation=self._generations[tenant_id],
                )
            return changed

    def max_version(self) -> int | None:
        with self._lock:
            return max(self._versions.values()) if self._versions else None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "current_version": max(self._versions.values()) if self._versions else None,
                "tenants": len(self._versions),
                "invalidations": sum(self._invalidations.values()),
            }


def _coerce_version(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_tenant(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


class ReleaseSyncService:
    """Owns the cache, the poll loop and the ``/healthz.release_sync`` fragment."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        cache: ReleaseConfigCache | None = None,
        poll_interval_seconds: float = RELEASE_POLL_INTERVAL_SECONDS,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self.cache = cache or ReleaseConfigCache()
        self._poll_interval = poll_interval_seconds
        self._now = now or (lambda: datetime.now(UTC))
        self._last_poll_at: datetime | None = None
        self._last_poll_error: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    @property
    def poll_interval_seconds(self) -> float:
        return self._poll_interval

    # -- consumer path ---------------------------------------------------
    def handle_event(self, envelope: EventEnvelope) -> bool:
        """Apply one Tier A event; returns False when it was ignored.

        Safe to call from the consumer's watchdog thread: the cache is guarded
        by a plain ``threading.Lock`` and this method performs no I/O.
        """
        if envelope.event_type not in RELEASE_EVENT_TYPES:
            return False
        tenant_id = _coerce_tenant(envelope.payload.get("tenant_id") or envelope.tenant_id)
        if tenant_id is None:
            logger.warning(
                "release_sync.event_bad_tenant",
                event_id=envelope.event_id,
                event_type=envelope.event_type,
            )
            return False
        version = _coerce_version(envelope.payload.get("version"))
        changed = self.cache.apply(tenant_id, version)
        logger.info(
            "release_sync.event_applied",
            event_id=envelope.event_id,
            event_type=envelope.event_type,
            tenant_id=str(tenant_id),
            version=version,
            changed=changed,
        )
        return changed

    # -- poll fallback ---------------------------------------------------
    async def _latest_versions(self) -> dict[uuid.UUID, int]:
        async with self._session_factory() as session:
            rows = await session.execute(
                select(Release.tenant_id, func.max(Release.version))
                .select_from(ReleaseActivation)
                .join(Release, Release.release_id == ReleaseActivation.release_id)
                .where(ReleaseActivation.is_current.is_(True))
                .group_by(Release.tenant_id)
            )
            return {tenant_id: int(version) for tenant_id, version in rows if version is not None}

    async def poll_once(self) -> dict[uuid.UUID, int]:
        """Read the newest active version per tenant and invalidate on change.

        Never raises: a poll failure is recorded for ``/healthz`` and retried on
        the next tick, so a database blip cannot kill the background task.
        """
        try:
            versions = await self._latest_versions()
        except Exception as exc:
            self._last_poll_error = str(exc)[:200]
            logger.warning("release_sync.poll_failed", error=self._last_poll_error)
            return {}
        self._last_poll_error = None
        self._last_poll_at = self._now()
        for tenant_id, version in versions.items():
            self.cache.apply(tenant_id, version)
        return versions

    async def poll_forever(self) -> None:
        while not self._stop.is_set():
            await self.poll_once()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_interval)
            except TimeoutError:
                continue

    def start(self) -> None:
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self.poll_forever(), name="release-sync-poller")

    async def stop(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            logger.info("release_sync.poller_stopped")

    # -- health ----------------------------------------------------------
    def healthz_fragment(self) -> dict[str, Any]:
        """``/healthz.release_sync``; never raises and never changes the status."""
        now = self._now()
        stale: float | None = None
        if self._last_poll_at is not None:
            stale = max(0.0, (now - self._last_poll_at).total_seconds())
        return {
            "current_version": self.cache.max_version(),
            "last_poll_at": (
                self._last_poll_at.isoformat() if self._last_poll_at is not None else None
            ),
            "stale_seconds": round(stale, 1) if stale is not None else None,
            "poll_interval_seconds": self._poll_interval,
            "last_poll_error": self._last_poll_error,
            **{k: v for k, v in self.cache.snapshot().items() if k != "current_version"},
        }


__all__ = [
    "RELEASE_EVENT_TYPES",
    "RELEASE_POLL_INTERVAL_SECONDS",
    "ReleaseConfigCache",
    "ReleaseSyncService",
]
