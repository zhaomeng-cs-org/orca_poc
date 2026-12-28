"""Release snapshot, publish/rollback and activation contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ReleaseStatus = Literal["draft", "published", "archived"]
ActivationTargetType = Literal["tenant", "group", "user"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReleaseCreate(_Base):
    description: str | None = Field(default=None, max_length=2000)
    # Optional scoping keeps independent semantic models in one release while
    # still producing the fixed tenant-wide snapshot shape.
    model_ids: list[uuid.UUID] | None = None


class ReleaseUpdate(_Base):
    description: str | None = Field(default=None, max_length=2000)


class ReleaseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    release_id: uuid.UUID
    version: int
    semantic_version: int
    agent_version: int
    prompt_version: int
    snapshot: dict[str, Any]
    snapshot_hash: str
    status: ReleaseStatus
    description: str | None
    published_at: datetime | None
    published_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class ReleaseList(BaseModel):
    items: list[ReleaseRead]
    total: int
    limit: int
    offset: int


class ReleasePublishRequest(_Base):
    target_type: ActivationTargetType = "tenant"
    target_key: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=255)


class ActivationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    release_id: uuid.UUID
    target_type: ActivationTargetType
    target_key: str
    is_current: bool
    activated_at: datetime
    activated_by: uuid.UUID | None
    reason: str | None
    superseded_by: uuid.UUID | None
    created_at: datetime


class GateSummary(BaseModel):
    """Per-gate outcome so callers can tell a pass from an unchecked gate."""

    gate: str
    name: str
    status: Literal["pass", "fail"]
    error_count: int
    warning_count: int


class ReleasePublishResult(BaseModel):
    release: ReleaseRead
    activation: ActivationRead
    warnings: list[dict[str, str]] = Field(default_factory=list)
    gates: list[GateSummary] = Field(default_factory=list)


class RollbackTarget(_Base):
    target_type: ActivationTargetType
    target_key: str = Field(min_length=1, max_length=128)


class ReleaseRollbackRequest(_Base):
    targets: list[RollbackTarget] = Field(min_length=1)
    reason: str | None = Field(default=None, max_length=255)


class RollbackSkipped(BaseModel):
    target_type: ActivationTargetType
    target_key: str
    reason: str


class ReleaseRollbackResult(BaseModel):
    activations: list[ActivationRead] = Field(default_factory=list)
    skipped: list[RollbackSkipped] = Field(default_factory=list)
