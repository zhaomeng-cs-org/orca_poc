import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import {
  fetchMe,
  fetchMyPermissions,
  login as loginRequest,
  refresh as refreshRequest,
  type TenantSummary,
  type UserSummary,
} from '@/api/auth'
import { ApiError } from '@/api/client'
import { usePermissionStore } from '@/stores/permission'

const ACCESS_TOKEN_KEY = 'smq.access_token'
const REFRESH_TOKEN_KEY = 'smq.refresh_token'

function readStorage(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

export const useAuthStore = defineStore('auth', () => {
  const permission = usePermissionStore()

  const token = ref<string | null>(readStorage(ACCESS_TOKEN_KEY))
  const refreshToken = ref<string | null>(readStorage(REFRESH_TOKEN_KEY))
  const user = ref<UserSummary | null>(null)
  const tenant = ref<TenantSummary | null>(null)
  const roles = ref<string[]>([])
  const isSuperuser = ref(false)
  const loading = ref(false)
  const error = ref<string | null>(null)

  const isAuthenticated = computed(() => token.value !== null)
  const permissions = computed(() => permission.sortedCodes)

  function persistTokens(access: string | null, refresh: string | null): void {
    token.value = access
    refreshToken.value = refresh
    try {
      if (access === null) {
        localStorage.removeItem(ACCESS_TOKEN_KEY)
      } else {
        localStorage.setItem(ACCESS_TOKEN_KEY, access)
      }
      if (refresh === null) {
        localStorage.removeItem(REFRESH_TOKEN_KEY)
      } else {
        localStorage.setItem(REFRESH_TOKEN_KEY, refresh)
      }
    } catch {
      // Storage may be unavailable (private mode); tokens stay in memory only.
    }
  }

  async function fetchPermissionsIntoStore(): Promise<void> {
    if (!token.value) {
      return
    }
    const result = await fetchMyPermissions(token.value)
    permission.replace(result.permissions, result.roles)
    permission.setFingerprint(result.perm_fingerprint)
    roles.value = result.roles
  }

  /** Silent refresh: only a failing refresh drops the session. */
  async function refreshSession(): Promise<boolean> {
    const currentRefreshToken = refreshToken.value
    if (!currentRefreshToken) {
      return false
    }
    try {
      const result = await refreshRequest(currentRefreshToken)
      persistTokens(result.access_token, result.refresh_token)
      user.value = result.user
      tenant.value = result.tenant
      await fetchPermissionsIntoStore()
      return true
    } catch {
      logout()
      return false
    }
  }

  /** SMQ-AUTH-006 (perm_changed) or access-token expiry is refreshable. */
  function isRefreshable(cause: unknown): boolean {
    return (
      cause instanceof ApiError &&
      cause.status === 401 &&
      ['SMQ-AUTH-003', 'SMQ-AUTH-004', 'SMQ-AUTH-006'].includes(cause.code)
    )
  }

  async function loadPermissions(): Promise<void> {
    if (!token.value) {
      return
    }
    try {
      await fetchPermissionsIntoStore()
    } catch (cause) {
      if (isRefreshable(cause) && (await refreshSession())) {
        return
      }
      throw cause
    }
  }

  async function loadProfile(): Promise<void> {
    if (!token.value) {
      return
    }
    try {
      const me = await fetchMe(token.value)
      user.value = me
      tenant.value = me.tenant
      roles.value = me.roles
      isSuperuser.value = me.is_superuser
      permission.replace(permission.sortedCodes, me.roles)
    } catch (cause) {
      if (isRefreshable(cause) && (await refreshSession())) {
        return
      }
      throw cause
    }
  }

  async function login(email: string, password: string): Promise<void> {
    loading.value = true
    error.value = null
    try {
      const result = await loginRequest(email, password)
      persistTokens(result.access_token, result.refresh_token)
      user.value = result.user
      tenant.value = result.tenant
      await loadPermissions()
      await loadProfile()
    } catch (cause) {
      error.value = cause instanceof ApiError ? cause.message : '登录失败，请稍后重试'
      logout()
      throw cause
    } finally {
      loading.value = false
    }
  }

  /** Restore a persisted session after page reload (refresh handles expiry). */
  async function restore(): Promise<void> {
    if (!token.value && !refreshToken.value) {
      return
    }
    if (!token.value) {
      await refreshSession()
      return
    }
    try {
      await loadProfile()
      await loadPermissions()
    } catch {
      if (!(await refreshSession())) {
        logout()
      }
    }
  }

  function logout(): void {
    persistTokens(null, null)
    user.value = null
    tenant.value = null
    roles.value = []
    isSuperuser.value = false
    permission.clear()
  }

  return {
    token,
    refreshToken,
    user,
    tenant,
    roles,
    permissions,
    isSuperuser,
    loading,
    error,
    isAuthenticated,
    login,
    loadPermissions,
    loadProfile,
    refreshSession,
    restore,
    logout,
    /** UI authorization predicate; delegates to the flat permission store. */
    has: permission.has,
  }
})
