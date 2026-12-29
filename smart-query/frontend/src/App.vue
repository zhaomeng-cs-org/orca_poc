<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink, RouterView } from 'vue-router'

import { ADMIN_NAV, QUERY_RUN } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'

const auth = useAuthStore()
const permission = usePermissionStore()

const adminNav = computed(() =>
  ADMIN_NAV.filter((item) => auth.isAuthenticated && permission.hasAny(...item.permissions)),
)
</script>

<template>
  <div class="layout">
    <header class="topbar">
      <RouterLink class="brand" to="/">智能问数 <span>M0</span></RouterLink>
      <nav class="nav">
        <RouterLink to="/">概览</RouterLink>
        <RouterLink v-if="auth.isAuthenticated && auth.has(QUERY_RUN)" to="/query">问数</RouterLink>
        <RouterLink v-for="item in adminNav" :key="item.to" :to="item.to">
          {{ item.label }}
        </RouterLink>
        <RouterLink v-if="!auth.isAuthenticated" to="/login">登录</RouterLink>
        <button v-else type="button" class="link-button" @click="auth.logout()">退出</button>
      </nav>
    </header>
    <main class="content">
      <RouterView />
    </main>
  </div>
</template>

<style scoped>
.layout {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}
.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.75rem 1.5rem;
  border-bottom: 1px solid var(--border);
}
.brand {
  font-weight: 700;
  color: var(--text);
  text-decoration: none;
}
.brand span {
  font-size: 0.75rem;
  color: var(--muted);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 1px 6px;
  margin-left: 4px;
}
.nav {
  display: flex;
  gap: 1rem;
  align-items: center;
}
.nav a {
  color: var(--muted);
  text-decoration: none;
}
.nav a.router-link-active {
  color: var(--primary);
}
.link-button {
  background: none;
  border: none;
  color: var(--muted);
  cursor: pointer;
  font: inherit;
}
.content {
  flex: 1;
  padding: 1.5rem;
}
</style>
