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

/** Nav/route grouped read gates, so menus hide before a click can 403. */
export const ADMIN_NAV: ReadonlyArray<{
  to: string
  label: string
  permission: PermissionCode
}> = [
  { to: '/admin/datasources', label: '数据源', permission: DATASOURCE_READ },
  { to: '/admin/semantic', label: '语义层', permission: SEMANTIC_READ },
  { to: '/admin/releases', label: '发布与门禁', permission: RELEASE_READ },
]
