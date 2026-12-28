"""Pydantic request/response contracts for auth & RBAC (M0, architecture-approved).

Contract notes:
* ``TokenResponse`` fields are frozen: ``access_token, refresh_token,
  token_type="bearer", expires_in`` (seconds) ``user{id, username, display_name},
  tenant{id, code}``.
* ``PermissionsResponse`` is flat: ``permissions`` + ``roles`` (display only) and
  the optional ``perm_fingerprint``.
* ``username`` is the only login identifier. It accepts an email-shaped value;
  there is no separate ``email`` login parameter.
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class LoginRequest(BaseModel):
    username: EmailStr = Field(description="唯一登录标识；当前与 email 同值")
    password: str = Field(min_length=1, max_length=256)
    tenant_code: str | None = Field(
        default=None,
        description="租户编码；缺省为 default，仅在登录时解析一次并写入 token",
        examples=["default"],
    )


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class UserSummary(BaseModel):
    id: uuid.UUID
    username: str = Field(description="唯一登录标识；当前与 email 同值")
    display_name: str


class TenantSummary(BaseModel):
    id: uuid.UUID
    code: str


class TokenResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.access",
                "refresh_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.refresh",
                "token_type": "bearer",
                "expires_in": 1800,
                "user": {
                    "id": "6f1c3b46-6c1f-4d1a-9c1e-0b3b6bf0f9a1",
                    "username": "admin@smq.io",
                    "display_name": "Super Admin",
                },
                "tenant": {
                    "id": "0b0f6d5e-6d5a-4d1f-8a9b-2f8f0b6c9a11",
                    "code": "default",
                },
            }
        }
    )

    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(description="access token 有效期（秒）")
    user: UserSummary
    tenant: TenantSummary


class MeResponse(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    tenant: TenantSummary
    roles: list[str]
    is_superuser: bool


class PermissionsResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "permissions": ["role:read", "query:run", "session:read:self"],
                "roles": ["analyst"],
                "perm_fingerprint": "9f2c…",
            }
        }
    )

    permissions: list[str] = Field(description="扁平权限码列表")
    roles: list[str] = Field(description="角色码列表，仅用于展示，不承载授权语义")
    perm_fingerprint: str | None = Field(
        default=None, description="当前权限集合指纹，可选下发便于排查"
    )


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
    username: str
    perm_fingerprint: str


class PingResponse(BaseModel):
    service: str
    status: Literal["ok"] = "ok"


__all__ = [
    "LoginRequest",
    "MeResponse",
    "PermissionItem",
    "PermissionsResponse",
    "PingResponse",
    "RefreshRequest",
    "TenantSummary",
    "TokenResponse",
    "UserSummary",
    "WhoAmIResponse",
]
