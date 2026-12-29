/**
 * Permission codes used by the UI.
 *
 * Every value is typed as `PermissionCode`, which is generated from the
 * backend catalogue (app/core/permissions.py) by `npm run gen:api`. A typo or a
 * code the backend does not define is a compile error, and the unit test
 * asserts no other permission-like literal is scattered through the source.
 */
import type { PermissionCode } from '@/api/generated/permissions'

export const QUERY_RUN: PermissionCode = 'query:run'
export const QUERY_EXPORT: PermissionCode = 'query:export'
export const SESSION_READ_SELF: PermissionCode = 'session:read:self'

// datasources
export const DATASOURCE_READ: PermissionCode = 'datasource:read'
export const DATASOURCE_WRITE: PermissionCode = 'datasource:write'
export const DATASOURCE_TEST: PermissionCode = 'datasource:test'

// semantic layer / metrics
export const SEMANTIC_READ: PermissionCode = 'semantic:read'
export const SEMANTIC_WRITE: PermissionCode = 'semantic:write'
export const METRIC_READ: PermissionCode = 'metric:read'
export const METRIC_WRITE: PermissionCode = 'metric:write'

// releases / activation
export const RELEASE_READ: PermissionCode = 'release:read'
export const RELEASE_PUBLISH: PermissionCode = 'release:publish'
export const RELEASE_ROLLBACK: PermissionCode = 'release:rollback'

// audit / history / quotas
export const AUDIT_READ: PermissionCode = 'audit:read'
export const QUOTA_READ: PermissionCode = 'quota:read'

// agents / prompt versions
export const AGENT_READ: PermissionCode = 'agent:read'
export const AGENT_PUBLISH: PermissionCode = 'agent:publish'

/**
 * Nav/route grouped read gates, so menus hide before a click can 403.
 * An entry is visible when the user holds *any* of its permission codes —
 * query history is readable with either `session:read:self` or `audit:read`.
 */
export const ADMIN_NAV: ReadonlyArray<{
  to: string
  label: string
  permissions: readonly PermissionCode[]
}> = [
  { to: '/admin/datasources', label: '数据源', permissions: [DATASOURCE_READ] },
  { to: '/admin/semantic', label: '语义层', permissions: [SEMANTIC_READ] },
  { to: '/admin/releases', label: '发布与门禁', permissions: [RELEASE_READ] },
  { to: '/admin/query-history', label: '历史问答', permissions: [SESSION_READ_SELF, AUDIT_READ] },
  { to: '/admin/audit', label: '审计日志', permissions: [AUDIT_READ] },
  { to: '/admin/quota', label: '配额', permissions: [QUOTA_READ] },
  { to: '/admin/agents', label: 'Agent 版本', permissions: [AGENT_READ] },
]
