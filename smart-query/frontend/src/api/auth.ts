/** M0 auth API — field names mirror app/schemas/auth.py. */

import { apiRequest } from './client'

export interface UserSummary {
  id: string
  tenant_id: string
  email: string
  display_name: string
  is_superuser: boolean
}

export interface LoginResponse {
  access_token: string
  token_type: 'bearer'
  expires_in: number
  perm_fp: string
  user: UserSummary
}

export interface MeResponse extends UserSummary {
  status: string
}

export interface PermissionsResponse {
  user_id: string
  tenant_id: string
  perm_fp: string
  is_superuser: boolean
  permissions: string[]
}

export async function login(
  email: string,
  password: string,
  tenantCode?: string,
): Promise<LoginResponse> {
  return apiRequest<LoginResponse>('admin', '/auth/login', {
    method: 'POST',
    body: {
      email,
      password,
      ...(tenantCode ? { tenant_code: tenantCode } : {}),
    },
  })
}

export async function fetchMe(token: string): Promise<MeResponse> {
  return apiRequest<MeResponse>('admin', '/auth/me', { token })
}

export async function fetchMyPermissions(token: string): Promise<PermissionsResponse> {
  return apiRequest<PermissionsResponse>('admin', '/auth/me/permissions', { token })
}
