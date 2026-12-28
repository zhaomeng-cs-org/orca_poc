"""Pydantic request/response contracts for M0 auth & RBAC.

Field names here are the initial M0 contract; the architecture owner may still
rename them before M1 — see README "契约待确认".
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    tenant_code: str | None = Field(default=None, description="租户编码；缺省使用服务端默认租户")


class UserSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    display_name: str
    is_superuser: bool


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    perm_fp: str
    user: UserSummary


class MeResponse(UserSummary):
    status: str


class PermissionsResponse(BaseModel):
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    perm_fp: str
    is_superuser: bool
    permissions: list[str]


class PermissionItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    description: str | None
    resource_type: str
    action: str


class WhoAmIResponse(BaseModel):
    service: str
    user_id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    perm_fp: str


class PingResponse(BaseModel):
    service: str
    status: Literal["ok"] = "ok"
