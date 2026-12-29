import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

import type { PermissionCode } from '@/api/generated/permissions'
import { DATASOURCE_READ, QUERY_RUN, RELEASE_READ, SEMANTIC_READ } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'

declare module 'vue-router' {
  interface RouteMeta {
    requiresPermission?: PermissionCode
  }
}

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    name: 'home',
    component: () => import('@/views/HomeView.vue'),
  },
  {
    path: '/login',
    name: 'login',
    component: () => import('@/views/LoginView.vue'),
  },
  {
    path: '/query',
    name: 'query',
    component: () => import('@/views/QueryView.vue'),
    meta: { requiresPermission: QUERY_RUN },
  },
  {
    path: '/admin/datasources',
    name: 'admin-datasources',
    component: () => import('@/views/admin/DatasourcesView.vue'),
    meta: { requiresPermission: DATASOURCE_READ },
  },
  {
    path: '/admin/semantic',
    name: 'admin-semantic',
    component: () => import('@/views/admin/SemanticModelsView.vue'),
    meta: { requiresPermission: SEMANTIC_READ },
  },
  {
    path: '/admin/semantic/:modelId',
    name: 'admin-semantic-detail',
    component: () => import('@/views/admin/SemanticModelDetailView.vue'),
    meta: { requiresPermission: SEMANTIC_READ },
  },
  {
    path: '/admin/releases',
    name: 'admin-releases',
    component: () => import('@/views/admin/ReleasesView.vue'),
    meta: { requiresPermission: RELEASE_READ },
  },
  {
    path: '/forbidden',
    name: 'forbidden',
    component: () => import('@/views/ForbiddenView.vue'),
  },
  {
    path: '/:pathMatch(.*)*',
    name: 'not-found',
    component: () => import('@/views/NotFoundView.vue'),
  },
]

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes,
})

router.beforeEach(async (to) => {
  const required = to.meta.requiresPermission
  if (!required) return true
  const auth = useAuthStore()
  const permission = usePermissionStore()
  if (!auth.isAuthenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  // A reload restores tokens first and permissions asynchronously; wait for
  // the catalogue before deciding so a permitted user is not bounced.
  if (permission.size === 0) {
    try {
      await auth.loadPermissions()
    } catch {
      // A failing load leaves the set empty; the guard below rejects cleanly.
    }
  }
  if (!permission.has(required)) {
    return { name: 'forbidden', query: { need: required } }
  }
  return true
})

export default router
