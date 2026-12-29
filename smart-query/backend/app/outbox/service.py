"""Enqueue Tier A events in the same transaction as the state change.

Nothing here sends to RocketMQ: the row must be committed with the business
change it describes. ``app.outbox.relay`` owns delivery, retries and marking
rows ``sent``.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent
from app.models.semantic import Release, ReleaseActivation

RELEASE_PUBLISHED = "cp.release.published"
SEMANTIC_CHANGED = "cp.semantic.changed"

EVENT_VERSION = "1"


async def enqueue(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any] | None = None,
    event_id: uuid.UUID | None = None,
    event_version: str = EVENT_VERSION,
) -> OutboxEvent:
    """Stage one outbox row; the caller must commit the same transaction.

    Re-enqueuing the same ``event_id`` returns the existing row instead of
    raising a unique violation, so callers can retry a transaction safely.
    """
    if event_id is not None:
        existing = await session.scalar(select(OutboxEvent).where(OutboxEvent.event_id == event_id))
        if existing is not None:
            return existing
    row = OutboxEvent(
        tenant_id=tenant_id,
        event_id=event_id or uuid.uuid4(),
        event_type=event_type,
        event_version=event_version,
        payload=dict(payload or {}),
        status="pending",
    )
    session.add(row)
    return row


async def enqueue_release_published(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    release: Release,
    activation: ReleaseActivation,
) -> OutboxEvent:
    """Tier A: a release was published and activated."""
    return await enqueue(
        session,
        tenant_id=tenant_id,
        event_type=RELEASE_PUBLISHED,
        payload={
            "release_id": str(release.release_id),
            "version": release.version,
            "semantic_version": release.semantic_version,
            "agent_version": release.agent_version,
            "prompt_version": release.prompt_version,
            "snapshot_hash": release.snapshot_hash,
            "target_type": activation.target_type,
            "target_key": activation.target_key,
            "activation_id": str(activation.id),
        },
    )


async def enqueue_semantic_changed(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    model_id: uuid.UUID | None,
    action: str,
    resource: str,
    resource_id: uuid.UUID | str | None,
    details: dict[str, Any] | None = None,
) -> OutboxEvent:
    """Tier A: the semantic layer changed; consumers should re-read it."""
    payload: dict[str, Any] = {
        "model_id": str(model_id) if model_id is not None else None,
        "action": action,
        "resource": resource,
        "resource_id": str(resource_id) if resource_id is not None else None,
    }
    if details:
        payload.update(details)
    return await enqueue(
        session,
        tenant_id=tenant_id,
        event_type=SEMANTIC_CHANGED,
        payload=payload,
    )
