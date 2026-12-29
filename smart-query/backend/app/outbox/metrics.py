"""Producer-side outbox backlog metrics for ``/healthz``.

Canary proves the consumer *channel* works; it cannot prove the consumer keeps
up. The outbox is the producer-side counter-evidence: a pending row older than
two minutes means the relay (and therefore Tier A delivery) is not draining.

The query is one aggregate over ``cp_outbox``. Failures never raise: healthz
reports ``{"error": "..."}`` for this fragment and keeps every other field, and
crossing the alert threshold marks ``degraded`` **without** changing the HTTP
status (same style as ``database_pool``).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

STUCK_AFTER_MINUTES = 2
DEFAULT_ALERT_THRESHOLD = 100

_STUCK_SQL = text(
    """
    SELECT
        COUNT(*) AS pending_total,
        COUNT(*) FILTER (
            WHERE created_at < now() - (:minutes) * interval '1 minute'
        ) AS pending_stuck_over_2m
    FROM cp_outbox
    WHERE status = 'pending'
    """
)


async def outbox_health(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    alert_threshold: int = DEFAULT_ALERT_THRESHOLD,
) -> dict[str, Any]:
    """Return the ``/healthz.outbox`` fragment; never raises."""
    try:
        async with session_factory() as session:
            row = (await session.execute(_STUCK_SQL, {"minutes": STUCK_AFTER_MINUTES})).one()
        pending_total = int(row.pending_total or 0)
        stuck = int(row.pending_stuck_over_2m or 0)
    except Exception as exc:  # health reporting must never break the probe
        return {"error": str(exc)[:200]}
    return {
        "pending_total": pending_total,
        "pending_stuck_over_2m": stuck,
        "alert_threshold": alert_threshold,
        "degraded": stuck > alert_threshold,
    }
