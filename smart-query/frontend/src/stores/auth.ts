import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { fetchMe, fetchMyPermissions, login as loginRequest, type UserSummary } from '@/api/auth'
import { ApiError } from '@/api/client'

const TOKEN_STORAGE_KEY = 'smq.access_token'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(localStorage.getItem(TOKEN_STORAGE_KEY))
  const user = ref<UserSummary | null>(null)
  const permissions = ref<string[]>([])
  const isSuperuser = ref(false)
  const loading = ref(false)
  const error = ref<string | null>(null)

  const isAuthenticated = computed(() => token.value !== null)

  function persist(nextToken: string | null): void {
    token.value = nextToken
    if (nextToken === null) {
      localStorage.removeItem(TOKEN_STORAGE_KEY)
    } else {
      localStorage.setItem(TOKEN_STORAGE_KEY, nextToken)
    }
  }

  async function login(email: string, password: string): Promise<void> {
    loading.value = true
    error.value = null
    try {
      const result = await loginRequest(email, password)
      persist(result.access_token)
      user.value = result.user
      await loadPermissions()
    } catch (cause) {
      error.value = cause instanceof ApiError ? cause.message : '登录失败，请稍后重试'
      persist(null)
      throw cause
    } finally {
      loading.value = false
    }
  }

  async function loadPermissions(): Promise<void> {
    if (!token.value) {
      return
    }
    const result = await fetchMyPermissions(token.value)
    permissions.value = result.permissions
    isSuperuser.value = result.is_superuser
  }

  async function loadProfile(): Promise<void> {
    if (!token.value) {
      return
    }
    user.value = await fetchMe(token.value)
  }

  function logout(): void {
    persist(null)
    user.value = null
    permissions.value = []
    isSuperuser.value = false
  }

  return {
    token,
    user,
    permissions,
    isSuperuser,
    loading,
    error,
    isAuthenticated,
    login,
    loadPermissions,
    loadProfile,
    logout,
  }
})
