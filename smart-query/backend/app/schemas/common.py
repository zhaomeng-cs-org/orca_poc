"""Shared error-envelope schema (identical for admin-svc and query-svc)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ErrorDetail(BaseModel):
    code: str = Field(examples=["SMQ-AUTH-006"])
    message: str = Field(examples=["Permissions changed, refresh the access token"])
    trace_id: str = Field(examples=["4f8c1b7a9d2e4f0a8c6b5d3e2f1a0b9c"])
    details: dict[str, Any] = Field(
        default_factory=dict,
        examples=[{"reason": "perm_changed"}],
    )


class ErrorEnvelope(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "error": {
                    "code": "SMQ-AUTH-006",
                    "message": "Permissions changed, refresh the access token",
                    "trace_id": "4f8c1b7a9d2e4f0a8c6b5d3e2f1a0b9c",
                    "details": {"reason": "perm_changed"},
                }
            }
        }
    )

    error: ErrorDetail


ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorEnvelope, "description": "未认证或 token 失效（error.code 见契约）"},
    403: {"model": ErrorEnvelope, "description": "缺少所需权限（SMQ-RBAC-001）"},
    409: {"model": ErrorEnvelope, "description": "资源冲突（如数据源代码重复/仍被引用）"},
    413: {"model": ErrorEnvelope, "description": "上传文件超过大小上限（SMQ-COMMON-413）"},
    429: {"model": ErrorEnvelope, "description": "配额超限（SMQ-DP-007）"},
    415: {"model": ErrorEnvelope, "description": "不支持的请求 Content-Type（SMQ-COMMON-415）"},
    422: {
        "model": ErrorEnvelope,
        "description": "请求校验失败；字段明细在 error.details.field_errors",
    },
    503: {"model": ErrorEnvelope, "description": "依赖不可用（如严格模式下的 Redis）"},
}

__all__ = ["ERROR_RESPONSES", "ErrorDetail", "ErrorEnvelope"]
