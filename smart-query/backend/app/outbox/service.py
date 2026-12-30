"""Enqueue Tier A events in the same transaction as the state change.

Nothing here sends to RocketMQ: the row must be committed with the business
change it describes. ``app.outbox.relay`` owns delivery, retries and marking
rows ``sent``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outbox import OutboxEvent
from app.models.semantic import AgentConfig, Release, ReleaseActivation
from app.mq.events import (
    AGENT_ACTIVATED,
    RELEASE_ACTIVATED,
    SEMANTIC_CHANGED,
    assert_outbox_event_type,
)

__all__ = [
    "AGENT_ACTIVATED",
    "EVENT_VERSION",
    "RELEASE_ACTIVATED",
    "SEMANTIC_CHANGED",
    "enqueue",
    "enqueue_agent_activated",
    "enqueue_release_activated",
    "enqueue_semantic_changed",
]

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
    assert_outbox_event_type(event_type)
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


async def enqueue_release_activated(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    release: Release,
    activation: ReleaseActivation,
) -> OutboxEvent:
    """Tier A: a release was activated.

    The payload is self-describing (the envelope's ``occurred_at`` also survives
    in the row's ``created_at``) so a consumer can rebuild the envelope without
    reading control-plane tables.
    """
    occurred_at = datetime.now(UTC)
    return await enqueue(
        session,
        tenant_id=tenant_id,
        event_type=RELEASE_ACTIVATED,
        payload={
            "release_id": str(release.release_id),
            "tenant_id": str(tenant_id),
            "version": release.version,
            "occurred_at": occurred_at.isoformat(),
            "target_summary": {
                "target_type": activation.target_type,
                "target_key": activation.target_key,
            },
            "semantic_version": release.semantic_version,
            "agent_version": release.agent_version,
            "prompt_version": release.prompt_version,
            "snapshot_hash": release.snapshot_hash,
            "target_type": activation.target_type,
            "target_key": activation.target_key,
            "activation_id": str(activation.id),
        },
    )


async def enqueue_agent_activated(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    agent: AgentConfig,
) -> OutboxEvent:
    """Tier A: an agent config version became active.

    The data plane reloads the same way it does for a release, but this is its
    own event type (``cp.agent.activated``). ``release_id`` is ``None`` because
    an agent activation is not a snapshot release; consumers key off
    ``tenant_id``/``version``.
    """
    occurred_at = datetime.now(UTC)
    return await enqueue(
        session,
        tenant_id=tenant_id,
        event_type=AGENT_ACTIVATED,
        payload={
            "release_id": None,
            "tenant_id": str(tenant_id),
            "version": agent.version,
            "occurred_at": occurred_at.isoformat(),
            "target_summary": {
                "target_type": "agent",
                "target_key": agent.name,
            },
            "agent_id": str(agent.id),
            "agent_name": agent.name,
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
    release_id: uuid.UUID | None = None,
) -> OutboxEvent:
    """Tier A: the semantic layer changed; consumers should re-read it."""
    affected: list[str] = []
    if model_id is not None:
        affected.append(str(model_id))
    if resource_id is not None and str(resource_id) not in affected:
        affected.append(str(resource_id))
    payload: dict[str, Any] = {
        "model_id": str(model_id) if model_id is not None else None,
        "affected_ids": affected,
        "release_id": str(release_id) if release_id is not None else None,
        "action": action,
        "resource": resource,
        "resource_id": str(resource_id) if resource_id is not None else None,
        "tenant_id": str(tenant_id),
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    if details:
        payload.update(details)
    return await enqueue(
        session,
        tenant_id=tenant_id,
        event_type=SEMANTIC_CHANGED,
        payload=payload,
    )
