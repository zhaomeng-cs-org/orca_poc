"""Agent configuration and prompt template version management."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AgentConflictError, AgentImmutableError, AgentNotFoundError
from app.models.semantic import AgentConfig, PromptTemplate
from app.outbox.service import enqueue_agent_activated
from app.schemas.agent import (
    AgentConfigCreate,
    AgentConfigUpdate,
    PromptTemplateCreate,
    PromptTemplateUpdate,
)


@dataclass(frozen=True, slots=True)
class AgentPage:
    items: list[Any]
    total: int
    limit: int
    offset: int


def _not_found(what: str) -> AgentNotFoundError:
    return AgentNotFoundError(f"{what} not found", details={"reason": f"{what}_not_found"})


def _immutable(what: str) -> AgentImmutableError:
    return AgentImmutableError(
        f"{what} version is immutable after publish",
        details={"reason": "version_immutable"},
    )


async def _commit(session: AsyncSession, *, reason: str) -> None:
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise AgentConflictError(
            "Agent or prompt version conflict", details={"reason": reason}
        ) from None


async def get_agent(
    session: AsyncSession, tenant_id: uuid.UUID, agent_id: uuid.UUID
) -> AgentConfig:
    agent = await session.scalar(
        select(AgentConfig).where(AgentConfig.tenant_id == tenant_id, AgentConfig.id == agent_id)
    )
    if agent is None:
        raise _not_found("agent")
    return agent


async def list_agents(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    name: str | None = None,
    status: str | None = None,
) -> AgentPage:
    conditions = [AgentConfig.tenant_id == tenant_id]
    if name:
        conditions.append(AgentConfig.name == name)
    if status:
        conditions.append(AgentConfig.status == status)
    total = await session.scalar(select(func.count()).select_from(AgentConfig).where(*conditions))
    rows = await session.scalars(
        select(AgentConfig)
        .where(*conditions)
        .order_by(AgentConfig.name, AgentConfig.version.desc())
        .limit(limit)
        .offset(offset)
    )
    return AgentPage(list(rows.all()), int(total or 0), limit, offset)


async def _next_version(
    session: AsyncSession,
    model: Any,
    tenant_id: uuid.UUID,
    name: str,
    column: Any,
) -> int:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"agent-version:{tenant_id}:{name}"},
    )
    current = await session.scalar(
        select(func.max(model.version)).where(model.tenant_id == tenant_id, column == name)
    )
    return int(current or 0) + 1


async def create_agent(
    session: AsyncSession, tenant_id: uuid.UUID, payload: AgentConfigCreate
) -> AgentConfig:
    version = await _next_version(session, AgentConfig, tenant_id, payload.name, AgentConfig.name)
    agent = AgentConfig(
        tenant_id=tenant_id,
        version=version,
        status="draft",
        **payload.model_dump(),
    )
    session.add(agent)
    await _commit(session, reason="duplicate_agent_version")
    await session.refresh(agent)
    return agent


async def update_agent(
    session: AsyncSession, agent: AgentConfig, payload: AgentConfigUpdate
) -> AgentConfig:
    if agent.status != "draft":
        raise _immutable("agent")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(agent, field, value)
    await _commit(session, reason="duplicate_agent_version")
    await session.refresh(agent)
    return agent


async def delete_agent(session: AsyncSession, agent: AgentConfig) -> None:
    if agent.status != "draft":
        raise _immutable("agent")
    await session.delete(agent)
    await _commit(session, reason="agent_in_use")


async def publish_agent(session: AsyncSession, agent: AgentConfig) -> AgentConfig:
    if agent.status != "draft":
        raise AgentImmutableError(
            "Only draft agent versions can be published",
            details={"reason": "agent_not_draft", "status": agent.status},
        )
    # Serialise publishes of the same (tenant, name) so the archive-then-activate
    # pair is atomic; the partial unique index is only the final guard.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"agent-publish:{agent.tenant_id}:{agent.name}"},
    )
    # Another writer may have committed while we waited for the lock.
    await session.refresh(agent)
    if agent.status != "draft":
        raise AgentImmutableError(
            "Only draft agent versions can be published",
            details={"reason": "agent_not_draft", "status": agent.status},
        )
    previous = await session.scalar(
        select(AgentConfig).where(
            AgentConfig.tenant_id == agent.tenant_id,
            AgentConfig.name == agent.name,
            AgentConfig.status == "active",
            AgentConfig.id != agent.id,
        )
    )
    if previous is not None:
        previous.status = "archived"
        # Flush the archive before activating the new row: the partial unique
        # index is checked per statement, so both updates cannot be batched.
        await session.flush()
    agent.status = "active"
    # Same transaction as the activation: the data plane is told to reload only
    # if this publish actually commits.
    await enqueue_agent_activated(session, tenant_id=agent.tenant_id, agent=agent)
    await _commit(session, reason="duplicate_active_agent")
    await session.refresh(agent)
    return agent


# --------------------------------------------------------------------------
# prompt templates
# --------------------------------------------------------------------------
async def get_prompt(
    session: AsyncSession, tenant_id: uuid.UUID, prompt_id: uuid.UUID
) -> PromptTemplate:
    prompt = await session.scalar(
        select(PromptTemplate).where(
            PromptTemplate.tenant_id == tenant_id, PromptTemplate.id == prompt_id
        )
    )
    if prompt is None:
        raise _not_found("prompt")
    return prompt


async def list_prompts(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    code: str | None = None,
    status: str | None = None,
) -> AgentPage:
    conditions = [PromptTemplate.tenant_id == tenant_id]
    if code:
        conditions.append(PromptTemplate.code == code)
    if status:
        conditions.append(PromptTemplate.status == status)
    total = await session.scalar(
        select(func.count()).select_from(PromptTemplate).where(*conditions)
    )
    rows = await session.scalars(
        select(PromptTemplate)
        .where(*conditions)
        .order_by(PromptTemplate.code, PromptTemplate.version.desc())
        .limit(limit)
        .offset(offset)
    )
    return AgentPage(list(rows.all()), int(total or 0), limit, offset)


async def create_prompt(
    session: AsyncSession, tenant_id: uuid.UUID, payload: PromptTemplateCreate
) -> PromptTemplate:
    version = await _next_version(
        session, PromptTemplate, tenant_id, payload.code, PromptTemplate.code
    )
    prompt = PromptTemplate(
        tenant_id=tenant_id,
        version=version,
        status="draft",
        **payload.model_dump(),
    )
    session.add(prompt)
    await _commit(session, reason="duplicate_prompt_version")
    await session.refresh(prompt)
    return prompt


async def update_prompt(
    session: AsyncSession, prompt: PromptTemplate, payload: PromptTemplateUpdate
) -> PromptTemplate:
    if prompt.status != "draft":
        raise _immutable("prompt")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(prompt, field, value)
    await _commit(session, reason="duplicate_prompt_version")
    await session.refresh(prompt)
    return prompt


async def delete_prompt(session: AsyncSession, prompt: PromptTemplate) -> None:
    if prompt.status != "draft":
        raise _immutable("prompt")
    await session.delete(prompt)
    await _commit(session, reason="prompt_in_use")


async def publish_prompt(session: AsyncSession, prompt: PromptTemplate) -> PromptTemplate:
    if prompt.status != "draft":
        raise AgentImmutableError(
            "Only draft prompt versions can be published",
            details={"reason": "prompt_not_draft", "status": prompt.status},
        )
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"prompt-publish:{prompt.tenant_id}:{prompt.code}"},
    )
    await session.refresh(prompt)
    if prompt.status != "draft":
        raise AgentImmutableError(
            "Only draft prompt versions can be published",
            details={"reason": "prompt_not_draft", "status": prompt.status},
        )
    previous = await session.scalar(
        select(PromptTemplate).where(
            PromptTemplate.tenant_id == prompt.tenant_id,
            PromptTemplate.code == prompt.code,
            PromptTemplate.status == "active",
            PromptTemplate.id != prompt.id,
        )
    )
    if previous is not None:
        previous.status = "archived"
        await session.flush()
    prompt.status = "active"
    await _commit(session, reason="duplicate_active_prompt")
    await session.refresh(prompt)
    return prompt
