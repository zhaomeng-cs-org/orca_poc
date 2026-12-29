/**
 * Admin page smoke tests: three-state rendering and permission-hidden actions.
 * The API module is mocked so the pages render without a running backend.
 */
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { describe, expect, it, vi } from 'vitest'
import type { Component } from 'vue'

import { ApiError } from '@/api/client'
import DatasourcesView from '@/views/admin/DatasourcesView.vue'
import ReleasesView from '@/views/admin/ReleasesView.vue'
import SemanticModelsView from '@/views/admin/SemanticModelsView.vue'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'

vi.mock('@/api/admin', () => ({
  listDatasources: vi.fn(async () => ({ items: [], total: 0, limit: 50, offset: 0 })),
  listSemanticModels: vi.fn(async () => ({ items: [], total: 0, limit: 50, offset: 0 })),
  listReleases: vi.fn(async () => ({ items: [], total: 0, limit: 100, offset: 0 })),
  getActiveRelease: vi.fn(async () => {
    throw new ApiError('SMQ-REL-005', 'No active release', 404, {
      reason: 'no_active_release',
    })
  }),
  createDatasource: vi.fn(),
  updateDatasource: vi.fn(),
  deleteDatasource: vi.fn(),
  testDatasource: vi.fn(),
  testUnsavedDatasource: vi.fn(),
  createSemanticModel: vi.fn(),
  updateSemanticModel: vi.fn(),
  createRelease: vi.fn(),
  publishRelease: vi.fn(),
  rollbackRelease: vi.fn(),
}))

function mountWith(permissions: string[], component: Component) {
  const pinia = createPinia()
  const auth = useAuthStore(pinia)
  const permission = usePermissionStore(pinia)
  auth.token = 'test-token'
  auth.tenant = { id: 'tenant-1', code: 'default' }
  permission.replace(permissions, ['admin'])
  return mount(component, {
    global: { plugins: [pinia], stubs: { RouterLink: true } },
  })
}

describe('DatasourcesView', () => {
  it('shows the empty state without write/test actions for a read-only user', async () => {
    const wrapper = mountWith(['datasource:read'], DatasourcesView)
    await flushPromises()
    expect(wrapper.text()).toContain('还没有数据源')
    expect(wrapper.text()).not.toContain('新建数据源')
  })

  it('shows the create action when the user may write', async () => {
    const wrapper = mountWith(['datasource:read', 'datasource:write'], DatasourcesView)
    await flushPromises()
    expect(wrapper.text()).toContain('新建数据源')
  })
})

describe('SemanticModelsView', () => {
  it('renders the empty state and hides create without semantic:write', async () => {
    const wrapper = mountWith(['semantic:read'], SemanticModelsView)
    await flushPromises()
    expect(wrapper.text()).toContain('暂无语义模型')
    expect(wrapper.text()).not.toContain('新建模型')
  })

  it('renders create when semantic:write is present', async () => {
    const wrapper = mountWith(['semantic:read', 'semantic:write'], SemanticModelsView)
    await flushPromises()
    expect(wrapper.text()).toContain('新建模型')
  })
})

describe('ReleasesView', () => {
  it('shows an empty draft list and the no-activation state', async () => {
    const wrapper = mountWith(['release:read'], ReleasesView)
    await flushPromises()
    expect(wrapper.text()).toContain('没有符合条件的发布记录')
    expect(wrapper.text()).toContain('尚无激活记录')
    expect(wrapper.text()).not.toContain('创建发布草稿')
  })

  it('shows create and publish actions for release:publish', async () => {
    const wrapper = mountWith(['release:read', 'release:publish'], ReleasesView)
    await flushPromises()
    expect(wrapper.text()).toContain('创建发布草稿')
  })
})
