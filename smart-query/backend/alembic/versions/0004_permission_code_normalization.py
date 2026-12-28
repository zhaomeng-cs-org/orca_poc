"""Revision 4 — normalize permission codes to ``resource:action``.

The ``cp:`` / ``dp:`` prefix is dropped and the architecture-approved action
vocabulary is applied. Legacy codes are renamed in place and keep their role
links; when the target row already exists the links are merged into it and
duplicated ``(role_id, permission_id)`` pairs are skipped. ``cp:permission:read``
has no row of its own in the new catalogue, so it folds into ``role:read`` and
existing grants survive the rename instead of needing a manual re-grant.
Only truly orphaned legacy codes (no counterpart at all) are deleted together
with their links. New catalogue entries are inserted for every tenant so a
migrated database is usable before the next seed run.

Downgrade restores the legacy names/metadata and re-creates the deleted legacy
catalogue rows, but **role links of the deleted orphan codes are not
restorable** (the rows were removed during upgrade). The system has not been
deployed yet, so this asymmetry is accepted; it is documented in README.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# (code, name, resource_type, action, description)
NEW_CATALOGUE: tuple[tuple[str, str, str, str, str], ...] = (
    ("semantic:read", "查看语义层", "semantic", "read", "读取语义模型/表/字段"),
    ("semantic:write", "管理语义层", "semantic", "write", "创建/修改语义模型"),
    ("semantic:publish", "发布语义层", "semantic", "publish", "发布语义层变更"),
    ("metric:read", "查看指标", "metric", "read", "读取指标定义"),
    ("metric:write", "管理指标", "metric", "write", "创建/修改指标"),
    ("metric:approve", "审核指标", "metric", "approve", "审核通过指标定义"),
    ("datasource:read", "查看数据源", "datasource", "read", "读取数据源配置（脱敏）"),
    ("datasource:write", "管理数据源", "datasource", "write", "创建/修改数据源"),
    ("datasource:test", "测试数据源", "datasource", "test", "测试数据源连通性"),
    ("agent:read", "查看 Agent 配置", "agent", "read", "读取 Agent 与提示词配置"),
    ("agent:write", "管理 Agent 配置", "agent", "write", "创建/修改 Agent 与提示词配置"),
    ("agent:publish", "发布 Agent 配置", "agent", "publish", "发布 Agent 配置"),
    ("release:read", "查看发布", "release", "read", "读取发布快照"),
    ("release:publish", "发布", "release", "publish", "创建不可变发布快照"),
    ("release:rollback", "回滚发布", "release", "rollback", "回滚到历史发布快照"),
    ("query:run", "执行问数", "query", "run", "发起问数请求"),
    ("query:export", "导出问数结果", "query", "export", "导出问数结果为文件"),
    ("session:read:self", "查看本人会话", "session", "read:self", "读取本人的会话与轮次"),
    ("session:read:all", "查看全部会话", "session", "read:all", "读取租户内全部会话"),
    ("audit:read", "查看审计", "audit", "read", "读取审计日志"),
    ("quota:read", "查看配额", "quota", "read", "读取配额策略与用量"),
    ("quota:write", "管理配额", "quota", "write", "创建/修改配额策略"),
    ("user:read", "查看用户", "user", "read", "读取用户列表与详情"),
    ("user:write", "管理用户", "user", "write", "创建/修改/停用用户"),
    ("role:read", "查看角色", "role", "read", "读取角色与授权关系"),
    ("role:write", "管理角色", "role", "write", "创建/修改角色与授权关系"),
)

NEW_BY_CODE = {row[0]: row for row in NEW_CATALOGUE}

# Legacy catalogue entries needed to downgrade. Values: (code, name, resource,
# action, description).
LEGACY_CATALOGUE: dict[str, tuple[str, str, str, str, str]] = {
    "cp:tenant:read": ("cp:tenant:read", "查看租户", "tenant", "read", "读取租户信息"),
    "cp:tenant:write": ("cp:tenant:write", "管理租户", "tenant", "write", "创建/修改租户"),
    "cp:user:read": ("cp:user:read", "查看用户", "user", "read", "读取用户列表与详情"),
    "cp:user:write": ("cp:user:write", "管理用户", "user", "write", "创建/修改用户"),
    "cp:role:read": ("cp:role:read", "查看角色", "role", "read", "读取角色与授权关系"),
    "cp:role:write": ("cp:role:write", "管理角色", "role", "write", "创建/修改角色与授权关系"),
    "cp:permission:read": (
        "cp:permission:read",
        "查看权限点",
        "permission",
        "read",
        "读取权限点目录",
    ),
    "cp:datasource:read": (
        "cp:datasource:read",
        "查看数据源",
        "datasource",
        "read",
        "读取数据源配置（脱敏）",
    ),
    "cp:datasource:write": (
        "cp:datasource:write",
        "管理数据源",
        "datasource",
        "write",
        "创建/修改数据源",
    ),
    "cp:semantic:read": (
        "cp:semantic:read",
        "查看语义层",
        "semantic",
        "read",
        "读取语义模型/表/字段",
    ),
    "cp:semantic:write": (
        "cp:semantic:write",
        "管理语义层",
        "semantic",
        "write",
        "创建/修改语义模型",
    ),
    "cp:metric:read": ("cp:metric:read", "查看指标", "metric", "read", "读取指标定义"),
    "cp:metric:write": ("cp:metric:write", "管理指标", "metric", "write", "创建/修改指标"),
    "cp:agent:read": (
        "cp:agent:read",
        "查看 Agent 配置",
        "agent",
        "read",
        "读取 Agent 与提示词配置",
    ),
    "cp:agent:write": (
        "cp:agent:write",
        "管理 Agent 配置",
        "agent",
        "write",
        "创建/修改 Agent 与提示词配置",
    ),
    "cp:release:read": ("cp:release:read", "查看发布", "release", "read", "读取发布快照"),
    "cp:release:publish": (
        "cp:release:publish",
        "发布",
        "release",
        "publish",
        "创建不可变发布快照",
    ),
    "cp:eval:read": ("cp:eval:read", "查看评测", "eval", "read", "读取评测集与用例"),
    "cp:eval:write": ("cp:eval:write", "管理评测", "eval", "write", "创建/修改评测集与用例"),
    "cp:quota:read": ("cp:quota:read", "查看配额", "quota", "read", "读取配额策略与用量"),
    "cp:quota:write": ("cp:quota:write", "管理配额", "quota", "write", "创建/修改配额策略"),
    "cp:audit:read": ("cp:audit:read", "查看审计", "audit", "read", "读取审计日志"),
    "dp:query:read": ("dp:query:read", "查询会话读取", "query", "read", "读取会话与轮次"),
    "dp:query:execute": ("dp:query:execute", "执行问数", "query", "execute", "发起问数请求"),
    "dp:feedback:write": (
        "dp:feedback:write",
        "提交反馈",
        "feedback",
        "write",
        "对问数结果提交反馈",
    ),
}

# old code -> new code (1:1; links move with the row)
LEGACY_TO_NEW: dict[str, str] = {
    "cp:semantic:read": "semantic:read",
    "cp:semantic:write": "semantic:write",
    "cp:metric:read": "metric:read",
    "cp:metric:write": "metric:write",
    "cp:datasource:read": "datasource:read",
    "cp:datasource:write": "datasource:write",
    "cp:agent:read": "agent:read",
    "cp:agent:write": "agent:write",
    "cp:release:read": "release:read",
    "cp:release:publish": "release:publish",
    "cp:quota:read": "quota:read",
    "cp:quota:write": "quota:write",
    "cp:user:read": "user:read",
    "cp:user:write": "user:write",
    "cp:role:read": "role:read",
    "cp:role:write": "role:write",
    "cp:audit:read": "audit:read",
    "dp:query:execute": "query:run",
    "dp:query:read": "session:read:self",
}

# Legacy codes that fold into an existing new code instead of owning a row.
# Their role links are merged into the target (duplicates skipped) and the old
# row is removed; this is what keeps pre-existing grants working after upgrade.
LEGACY_ALIASES: dict[str, str] = {
    "cp:permission:read": "role:read",
}

# Renames in execution order: direct mappings first so the alias target above
# already exists when the merge runs.
LEGACY_RENAMES: tuple[tuple[str, str], ...] = (
    *LEGACY_TO_NEW.items(),
    *LEGACY_ALIASES.items(),
)

NEW_TO_LEGACY: dict[str, str] = {new: old for old, new in LEGACY_TO_NEW.items()}

# Codes present in the legacy catalogue but truly orphaned by the new one.
LEGACY_ONLY: tuple[str, ...] = tuple(
    code for code in LEGACY_CATALOGUE if code not in LEGACY_TO_NEW and code not in LEGACY_ALIASES
)

# Codes introduced by the new catalogue (dropped on downgrade).
NEW_ONLY: tuple[str, ...] = tuple(code for code in NEW_BY_CODE if code not in NEW_TO_LEGACY)


def _tenants(bind: sa.Connection) -> list[str]:
    return list(bind.execute(sa.text("SELECT id FROM cp_tenant")).scalars().all())


def _insert_permission(
    bind: sa.Connection,
    *,
    tenant_id: str,
    definition: tuple[str, str, str, str, str],
    align_existing: bool,
) -> None:
    code, name, resource_type, action, description = definition
    suffix = (
        "ON CONFLICT (tenant_id, code) DO UPDATE SET "
        "name = EXCLUDED.name, description = EXCLUDED.description, "
        "resource_type = EXCLUDED.resource_type, action = EXCLUDED.action"
        if align_existing
        else "ON CONFLICT (tenant_id, code) DO NOTHING"
    )
    bind.execute(
        sa.text(
            "INSERT INTO cp_permission "
            "(id, tenant_id, code, name, description, resource_type, action) "
            "VALUES (gen_random_uuid(), :tenant_id, :code, :name, :description, "
            ":resource_type, :action) " + suffix
        ),
        {
            "tenant_id": tenant_id,
            "code": code,
            "name": name,
            "description": description,
            "resource_type": resource_type,
            "action": action,
        },
    )


def _rename_permission(
    bind: sa.Connection,
    *,
    old_code: str,
    new_definition: tuple[str, str, str, str, str],
) -> None:
    """Rename old_code to new_code, merging role links when both rows exist."""
    new_code, name, resource_type, action, description = new_definition
    rows = bind.execute(
        sa.text("SELECT id, tenant_id FROM cp_permission WHERE code = :code"),
        {"code": old_code},
    ).all()
    for old_id, tenant_id in rows:
        target = bind.execute(
            sa.text("SELECT id FROM cp_permission WHERE tenant_id = :tenant_id AND code = :code"),
            {"tenant_id": tenant_id, "code": new_code},
        ).first()
        if target is None:
            bind.execute(
                sa.text(
                    "UPDATE cp_permission SET code = :code, name = :name, "
                    "description = :description, resource_type = :resource_type, "
                    "action = :action, updated_at = now() WHERE id = :id"
                ),
                {
                    "code": new_code,
                    "name": name,
                    "description": description,
                    "resource_type": resource_type,
                    "action": action,
                    "id": old_id,
                },
            )
            continue
        new_id = target[0]
        bind.execute(
            sa.text(
                "INSERT INTO cp_role_permission (id, tenant_id, role_id, permission_id) "
                "SELECT gen_random_uuid(), rp.tenant_id, rp.role_id, :new_id "
                "FROM cp_role_permission rp WHERE rp.permission_id = :old_id "
                "ON CONFLICT (role_id, permission_id) DO NOTHING"
            ),
            {"new_id": new_id, "old_id": old_id},
        )
        bind.execute(sa.text("DELETE FROM cp_permission WHERE id = :id"), {"id": old_id})


def upgrade() -> None:
    bind = op.get_bind()

    for old_code, new_code in LEGACY_RENAMES:
        _rename_permission(bind, old_code=old_code, new_definition=NEW_BY_CODE[new_code])

    # Drop every remaining prefixed code (tenant/permission/eval/feedback legacy).
    bind.execute(sa.text("DELETE FROM cp_permission WHERE code LIKE 'cp:%' OR code LIKE 'dp:%'"))

    for tenant_id in _tenants(bind):
        for definition in NEW_CATALOGUE:
            _insert_permission(
                bind, tenant_id=tenant_id, definition=definition, align_existing=True
            )


def downgrade() -> None:
    bind = op.get_bind()

    for code in NEW_ONLY:
        bind.execute(sa.text("DELETE FROM cp_permission WHERE code = :code"), {"code": code})

    for new_code, old_code in NEW_TO_LEGACY.items():
        _rename_permission(bind, old_code=new_code, new_definition=LEGACY_CATALOGUE[old_code])

    # Re-create legacy catalogue rows that upgrade deleted. Role links for these
    # rows cannot be restored (they were removed with the rows).
    for tenant_id in _tenants(bind):
        for legacy_code in LEGACY_ONLY:
            _insert_permission(
                bind,
                tenant_id=tenant_id,
                definition=LEGACY_CATALOGUE[legacy_code],
                align_existing=False,
            )
