"""Agent configuration and prompt template version contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

VersionStatus = Literal["draft", "active", "archived"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentConfigCreate(_Base):
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    llm_model: str = Field(min_length=1, max_length=128)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    system_prompt: str | None = Field(default=None, max_length=100_000)
    tools: list[Any] = Field(default_factory=list)
    config: dict[str, Any] = Field(default_factory=dict)


class AgentConfigUpdate(_Base):
    description: str | None = Field(default=None, max_length=2000)
    llm_model: str | None = Field(default=None, min_length=1, max_length=128)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    system_prompt: str | None = Field(default=None, max_length=100_000)
    tools: list[Any] | None = None
    config: dict[str, Any] | None = None


class AgentConfigRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    llm_model: str
    temperature: float
    max_tokens: int | None
    system_prompt: str | None
    tools: list[Any]
    config: dict[str, Any]
    version: int
    status: VersionStatus
    created_at: datetime
    updated_at: datetime


class AgentConfigList(BaseModel):
    items: list[AgentConfigRead]
    total: int
    limit: int
    offset: int


class PromptTemplateCreate(_Base):
    code: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    template_type: str = Field(default="system", min_length=1, max_length=32)
    content: str = Field(min_length=1, max_length=200_000)
    variables: list[Any] = Field(default_factory=list)


class PromptTemplateUpdate(_Base):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    template_type: str | None = Field(default=None, min_length=1, max_length=32)
    content: str | None = Field(default=None, min_length=1, max_length=200_000)
    variables: list[Any] | None = None


class PromptTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    description: str | None
    template_type: str
    content: str
    variables: list[Any]
    version: int
    status: VersionStatus
    created_at: datetime
    updated_at: datetime


class PromptTemplateList(BaseModel):
    items: list[PromptTemplateRead]
    total: int
    limit: int
    offset: int
