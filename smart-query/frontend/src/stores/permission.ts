/**
 * Permission store — flat permission codes as a `Set<string>`.
 *
 * Contract: `/auth/me/permissions` returns a flat list; roles are display-only
 * and must never be used for authorization decisions. UI guards should call
 * `has('role:write')`, not inspect role names.
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

export const usePermissionStore = defineStore('permission', () => {
  const codes = ref<Set<string>>(new Set())
  const roles = ref<string[]>([])
  const fingerprint = ref<string | null>(null)

  const sortedCodes = computed(() => [...codes.value].sort())
  const size = computed(() => codes.value.size)

  function replace(next: Iterable<string>, nextRoles: string[] = []): void {
    codes.value = new Set(next)
    roles.value = [...nextRoles]
  }

  function setFingerprint(value: string | null): void {
    fingerprint.value = value
  }

  /** Single authorization predicate for the whole UI. */
  function has(code: string): boolean {
    return codes.value.has(code)
  }

  function hasAny(...wanted: string[]): boolean {
    return wanted.some((code) => codes.value.has(code))
  }

  function hasAll(...wanted: string[]): boolean {
    return wanted.every((code) => codes.value.has(code))
  }

  function clear(): void {
    codes.value = new Set()
    roles.value = []
    fingerprint.value = null
  }

  return {
    codes,
    sortedCodes,
    roles,
    fingerprint,
    size,
    replace,
    setFingerprint,
    has,
    hasAny,
    hasAll,
    clear,
  }
})
