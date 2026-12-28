"""Permission catalogue and permission-fingerprint helpers.

Contract (architecture-approved): permission codes are ``resource:action`` with
no ``cp:`` / ``dp:`` prefix. Actions are fixed to
``read | write | publish | rollback | test | approve | run | export | self/all``.

The catalogue below is the single source of truth for:
* the startup seed (``app.core.bootstrap``),
* the Alembic data migration ``0004`` (frozen copy, must be kept aligned),
* the protected endpoints' ``require_permission(...)`` dependencies.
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


def _perm(
    code: str,
    name: str,
    resource_type: str,
    action: str,
    description: str,
) -> PermissionDef:
    return PermissionDef(
        code=code,
        name=name,
        resource_type=resource_type,
        action=action,
        description=description,
    )


DEFAULT_PERMISSIONS: tuple[PermissionDef, ...] = (
    _perm("semantic:read", "查看语义层", "semantic", "read", "读取语义模型/表/字段"),
    _perm("semantic:write", "管理语义层", "semantic", "write", "创建/修改语义模型"),
    _perm("semantic:publish", "发布语义层", "semantic", "publish", "发布语义层变更"),
    _perm("metric:read", "查看指标", "metric", "read", "读取指标定义"),
    _perm("metric:write", "管理指标", "metric", "write", "创建/修改指标"),
    _perm("metric:approve", "审核指标", "metric", "approve", "审核通过指标定义"),
    _perm("datasource:read", "查看数据源", "datasource", "read", "读取数据源配置（脱敏）"),
    _perm("datasource:write", "管理数据源", "datasource", "write", "创建/修改数据源"),
    _perm("datasource:test", "测试数据源", "datasource", "test", "测试数据源连通性"),
    _perm("agent:read", "查看 Agent 配置", "agent", "read", "读取 Agent 与提示词配置"),
    _perm("agent:write", "管理 Agent 配置", "agent", "write", "创建/修改 Agent 与提示词配置"),
    _perm("agent:publish", "发布 Agent 配置", "agent", "publish", "发布 Agent 配置"),
    _perm("release:read", "查看发布", "release", "read", "读取发布快照"),
    _perm("release:publish", "发布", "release", "publish", "创建不可变发布快照"),
    _perm("release:rollback", "回滚发布", "release", "rollback", "回滚到历史发布快照"),
    _perm("query:run", "执行问数", "query", "run", "发起问数请求"),
    _perm("query:export", "导出问数结果", "query", "export", "导出问数结果为文件"),
    _perm("session:read:self", "查看本人会话", "session", "read:self", "读取本人的会话与轮次"),
    _perm("session:read:all", "查看全部会话", "session", "read:all", "读取租户内全部会话"),
    _perm("audit:read", "查看审计", "audit", "read", "读取审计日志"),
    _perm("quota:read", "查看配额", "quota", "read", "读取配额策略与用量"),
    _perm("quota:write", "管理配额", "quota", "write", "创建/修改配额策略"),
    _perm("user:read", "查看用户", "user", "read", "读取用户列表与详情"),
    _perm("user:write", "管理用户", "user", "write", "创建/修改/停用用户"),
    _perm("role:read", "查看角色", "role", "read", "读取角色与授权关系"),
    _perm("role:write", "管理角色", "role", "write", "创建/修改角色与授权关系"),
)

PERMISSION_CODES: frozenset[str] = frozenset(item.code for item in DEFAULT_PERMISSIONS)


def permission_fingerprint(codes: Iterable[str]) -> str:
    """Stable hash of a permission set; changes whenever RBAC changes."""
    normalized = "\n".join(sorted(set(codes)))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
