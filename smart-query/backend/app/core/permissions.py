"""Permission catalogue and permission-fingerprint helpers.

The catalogue is the single source of truth for permission points used by the
``require_permission("...")`` dependency and by the startup seed.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PermissionDef:
    code: str
    name: str
    resource_type: str
    action: str
    description: str


def _p(code: str, name: str, description: str) -> PermissionDef:
    parts = code.split(":")
    resource_type = parts[1] if len(parts) > 1 else code
    action = parts[-1] if len(parts) > 1 else "*"
    return PermissionDef(
        code=code,
        name=name,
        resource_type=resource_type,
        action=action,
        description=description,
    )


# Control-plane (``cp:``) points are consumed by admin-svc; data-plane
# (``dp:``) points by query-svc. Both share the same dependency implementation.
DEFAULT_PERMISSIONS: tuple[PermissionDef, ...] = (
    _p("cp:tenant:read", "查看租户", "读取租户信息"),
    _p("cp:tenant:write", "管理租户", "创建/修改租户"),
    _p("cp:user:read", "查看用户", "读取用户列表与详情"),
    _p("cp:user:write", "管理用户", "创建/修改用户"),
    _p("cp:role:read", "查看角色", "读取角色与授权关系"),
    _p("cp:role:write", "管理角色", "创建/修改角色与授权关系"),
    _p("cp:permission:read", "查看权限点", "读取权限点目录"),
    _p("cp:datasource:read", "查看数据源", "读取数据源配置（脱敏）"),
    _p("cp:datasource:write", "管理数据源", "创建/修改数据源"),
    _p("cp:semantic:read", "查看语义层", "读取语义模型/表/字段"),
    _p("cp:semantic:write", "管理语义层", "创建/修改语义模型"),
    _p("cp:metric:read", "查看指标", "读取指标定义"),
    _p("cp:metric:write", "管理指标", "创建/修改指标"),
    _p("cp:agent:read", "查看 Agent 配置", "读取 Agent 与提示词配置"),
    _p("cp:agent:write", "管理 Agent 配置", "创建/修改 Agent 与提示词配置"),
    _p("cp:release:read", "查看发布", "读取发布快照"),
    _p("cp:release:publish", "发布", "创建不可变发布快照"),
    _p("cp:eval:read", "查看评测", "读取评测集与用例"),
    _p("cp:eval:write", "管理评测", "创建/修改评测集与用例"),
    _p("cp:quota:read", "查看配额", "读取配额策略与用量"),
    _p("cp:quota:write", "管理配额", "创建/修改配额策略"),
    _p("cp:audit:read", "查看审计", "读取审计日志"),
    _p("dp:query:read", "查询会话读取", "读取会话与轮次"),
    _p("dp:query:execute", "执行问数", "发起问数请求"),
    _p("dp:feedback:write", "提交反馈", "对问数结果提交反馈"),
)


def permission_fingerprint(codes: Iterable[str]) -> str:
    """Stable hash of a permission set; changes whenever RBAC changes."""
    normalized = "\n".join(sorted(set(codes)))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
