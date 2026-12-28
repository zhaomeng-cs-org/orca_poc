"""Agent configuration and prompt template version management APIs."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.rbac import Principal, require_permission
from app.schemas.agent import (
    AgentConfigCreate,
    AgentConfigList,
    AgentConfigRead,
    AgentConfigUpdate,
    PromptTemplateCreate,
    PromptTemplateList,
    PromptTemplateRead,
    PromptTemplateUpdate,
    VersionStatus,
)
from app.schemas.common import ERROR_RESPONSES
from app.services import agent as service

router = APIRouter(tags=["agents"])

ReadPrincipal = Annotated[Principal, Depends(require_permission("agent:read"))]
WritePrincipal = Annotated[Principal, Depends(require_permission("agent:write"))]
PublishPrincipal = Annotated[Principal, Depends(require_permission("agent:publish"))]
SessionDep = Annotated[AsyncSession, Depends(get_session)]


# --------------------------------------------------------------------------
# agents
# --------------------------------------------------------------------------
@router.get("/agents", response_model=AgentConfigList, responses=ERROR_RESPONSES)
async def list_agents(
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    name: str | None = None,
    status_filter: Annotated[VersionStatus | None, Query(alias="status")] = None,
) -> AgentConfigList:
    page = await service.list_agents(
        session,
        principal.tenant_id,
        limit=limit,
        offset=offset,
        name=name,
        status=status_filter,
    )
    return AgentConfigList(
        items=[AgentConfigRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/agents",
    response_model=AgentConfigRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_agent(
    payload: AgentConfigCreate,
    principal: WritePrincipal,
    session: SessionDep,
) -> AgentConfigRead:
    agent = await service.create_agent(session, principal.tenant_id, payload)
    return AgentConfigRead.model_validate(agent)


@router.get("/agents/{agent_id}", response_model=AgentConfigRead, responses=ERROR_RESPONSES)
async def get_agent(
    agent_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
) -> AgentConfigRead:
    agent = await service.get_agent(session, principal.tenant_id, agent_id)
    return AgentConfigRead.model_validate(agent)


@router.patch("/agents/{agent_id}", response_model=AgentConfigRead, responses=ERROR_RESPONSES)
async def update_agent(
    agent_id: uuid.UUID,
    payload: AgentConfigUpdate,
    principal: WritePrincipal,
    session: SessionDep,
) -> AgentConfigRead:
    agent = await service.get_agent(session, principal.tenant_id, agent_id)
    agent = await service.update_agent(session, agent, payload)
    return AgentConfigRead.model_validate(agent)


@router.delete(
    "/agents/{agent_id}", status_code=status.HTTP_204_NO_CONTENT, responses=ERROR_RESPONSES
)
async def delete_agent(
    agent_id: uuid.UUID,
    principal: WritePrincipal,
    session: SessionDep,
) -> Response:
    agent = await service.get_agent(session, principal.tenant_id, agent_id)
    await service.delete_agent(session, agent)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/agents/{agent_id}/publish",
    response_model=AgentConfigRead,
    responses=ERROR_RESPONSES,
)
async def publish_agent(
    agent_id: uuid.UUID,
    principal: PublishPrincipal,
    session: SessionDep,
) -> AgentConfigRead:
    agent = await service.get_agent(session, principal.tenant_id, agent_id)
    agent = await service.publish_agent(session, agent)
    return AgentConfigRead.model_validate(agent)


# --------------------------------------------------------------------------
# prompt templates
# --------------------------------------------------------------------------
@router.get("/prompt-templates", response_model=PromptTemplateList, responses=ERROR_RESPONSES)
async def list_prompts(
    principal: ReadPrincipal,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    code: str | None = None,
    status_filter: Annotated[VersionStatus | None, Query(alias="status")] = None,
) -> PromptTemplateList:
    page = await service.list_prompts(
        session,
        principal.tenant_id,
        limit=limit,
        offset=offset,
        code=code,
        status=status_filter,
    )
    return PromptTemplateList(
        items=[PromptTemplateRead.model_validate(item) for item in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/prompt-templates",
    response_model=PromptTemplateRead,
    status_code=status.HTTP_201_CREATED,
    responses=ERROR_RESPONSES,
)
async def create_prompt(
    payload: PromptTemplateCreate,
    principal: WritePrincipal,
    session: SessionDep,
) -> PromptTemplateRead:
    prompt = await service.create_prompt(session, principal.tenant_id, payload)
    return PromptTemplateRead.model_validate(prompt)


@router.get(
    "/prompt-templates/{prompt_id}",
    response_model=PromptTemplateRead,
    responses=ERROR_RESPONSES,
)
async def get_prompt(
    prompt_id: uuid.UUID,
    principal: ReadPrincipal,
    session: SessionDep,
) -> PromptTemplateRead:
    prompt = await service.get_prompt(session, principal.tenant_id, prompt_id)
    return PromptTemplateRead.model_validate(prompt)


@router.patch(
    "/prompt-templates/{prompt_id}",
    response_model=PromptTemplateRead,
    responses=ERROR_RESPONSES,
)
async def update_prompt(
    prompt_id: uuid.UUID,
    payload: PromptTemplateUpdate,
    principal: WritePrincipal,
    session: SessionDep,
) -> PromptTemplateRead:
    prompt = await service.get_prompt(session, principal.tenant_id, prompt_id)
    prompt = await service.update_prompt(session, prompt, payload)
    return PromptTemplateRead.model_validate(prompt)


@router.delete(
    "/prompt-templates/{prompt_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=ERROR_RESPONSES,
)
async def delete_prompt(
    prompt_id: uuid.UUID,
    principal: WritePrincipal,
    session: SessionDep,
) -> Response:
    prompt = await service.get_prompt(session, principal.tenant_id, prompt_id)
    await service.delete_prompt(session, prompt)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/prompt-templates/{prompt_id}/publish",
    response_model=PromptTemplateRead,
    responses=ERROR_RESPONSES,
)
async def publish_prompt(
    prompt_id: uuid.UUID,
    principal: PublishPrincipal,
    session: SessionDep,
) -> PromptTemplateRead:
    prompt = await service.get_prompt(session, principal.tenant_id, prompt_id)
    prompt = await service.publish_prompt(session, prompt)
    return PromptTemplateRead.model_validate(prompt)
