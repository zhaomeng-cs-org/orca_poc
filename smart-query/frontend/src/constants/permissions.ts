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
