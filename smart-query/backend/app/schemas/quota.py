"""Quota policy CRUD and effective-limit contracts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SubjectType = Literal["tenant", "user", "role"]
QuotaPeriod = Literal["day", "month"]


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuotaPolicyCreate(_Base):
    subject_type: SubjectType
    subject_key: str = Field(min_length=1, max_length=128)
    period: QuotaPeriod = "month"
    max_queries: int | None = Field(default=None, ge=0)
    max_rows: int | None = Field(default=None, ge=0)
    max_runtime_ms: int | None = Field(default=None, ge=0)
    max_llm_tokens: int | None = Field(default=None, ge=0)
    is_active: bool = True


class QuotaPolicyUpdate(_Base):
    subject_key: str | None = Field(default=None, min_length=1, max_length=128)
    period: QuotaPeriod | None = None
    max_queries: int | None = Field(default=None, ge=0)
    max_rows: int | None = Field(default=None, ge=0)
    max_runtime_ms: int | None = Field(default=None, ge=0)
    max_llm_tokens: int | None = Field(default=None, ge=0)
    is_active: bool | None = None


class QuotaPolicyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    subject_type: SubjectType
    subject_key: str
    period: QuotaPeriod
    max_queries: int | None
    max_rows: int | None
    max_runtime_ms: int | None
    max_llm_tokens: int | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class QuotaPolicyList(BaseModel):
    items: list[QuotaPolicyRead]
    total: int
    limit: int
    offset: int


class EffectiveQuota(BaseModel):
    max_queries: int | None
    max_rows: int | None
    max_runtime_ms: int | None
    max_llm_tokens: int | None


class EffectiveQuotaSource(BaseModel):
    max_queries: str
    max_rows: str
    max_runtime_ms: str
    max_llm_tokens: str


class EffectiveQuotaRead(BaseModel):
    """Resolved caps: user override > role override > tenant default.

    ``source`` names the winning subject (``user:<id>``, ``role:<key>``,
    ``tenant:<id>`` or ``none`` when no active policy exists).
    """

    user_id: uuid.UUID | None
    role_keys: list[str]
    period: QuotaPeriod
    effective: EffectiveQuota
    source: EffectiveQuotaSource


class EffectiveQuotaQuery(BaseModel):
    """Internal validation helper; the API binds query parameters directly."""

    user_id: uuid.UUID | None = None
    role_keys: list[str] = Field(default_factory=list)
    period: QuotaPeriod = "month"

    @model_validator(mode="after")
    def _dedupe_roles(self) -> EffectiveQuotaQuery:
        self.role_keys = sorted(set(self.role_keys))
        return self
