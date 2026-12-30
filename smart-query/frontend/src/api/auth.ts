/** M0 auth API — field names mirror app/schemas/auth.py (architecture-approved). */

import { apiRequest } from './client'

export interface UserSummary {
  id: string
  /** M0: same as the login email until a dedicated username column lands. */
  username: string
  display_name: string
}

export interface TenantSummary {
  id: string
  code: string
}

/** Frozen contract: access_token, refresh_token, token_type, expires_in, user, tenant. */
export interface TokenResponse {
  access_token: string
  refresh_token: string
  token_type: 'bearer'
  /** Access-token lifetime in seconds (1800). */
  expires_in: number
  user: UserSummary
  tenant: TenantSummary
}

export interface MeResponse {
  id: string
  username: string
  display_name: string
  tenant: TenantSummary
  roles: string[]
  is_superuser: boolean
}

/** Flat permission list; `roles` is display-only and carries no authorization. */
export interface PermissionsResponse {
  permissions: string[]
  roles: string[]
  perm_fingerprint: string | null
}

/** LoginRequest accepts only `username` (email-shaped values are allowed). */
export async function login(
  username: string,
  password: string,
  tenantCode?: string,
): Promise<TokenResponse> {
  return apiRequest<TokenResponse>('admin', '/auth/login', {
    method: 'POST',
    body: {
      username,
      password,
      ...(tenantCode ? { tenant_code: tenantCode } : {}),
    },
  })
}

export async function refresh(refreshToken: string): Promise<TokenResponse> {
  return apiRequest<TokenResponse>('admin', '/auth/refresh', {
    method: 'POST',
    body: { refresh_token: refreshToken },
  })
}

export async function fetchMe(token: string): Promise<MeResponse> {
  return apiRequest<MeResponse>('admin', '/auth/me', { token })
}

export async function fetchMyPermissions(token: string): Promise<PermissionsResponse> {
  return apiRequest<PermissionsResponse>('admin', '/auth/me/permissions', { token })
}
