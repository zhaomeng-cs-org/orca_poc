<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import { listAuditQueries, type AuditQueryRead } from '@/api/admin'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import { useAuthStore } from '@/stores/auth'
import { toUiError, type UiError } from '@/utils/adminErrors'

const auth = useAuthStore()

const PAGE_SIZE = 50
const items = ref<AuditQueryRead[]>([])
const total = ref(0)
const offset = ref(0)
const loading = ref(false)
const error = ref<UiError | null>(null)

const filters = reactive({
  user_id: '',
  status: '',
  started_at: '',
  ended_at: '',
})

function iso(value: string): string | undefined {
  if (!value) return undefined
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString()
}

async function load(): Promise<void> {
  if (!auth.token) return
  loading.value = true
  error.value = null
  try {
    const result = await listAuditQueries(auth.token, {
      limit: PAGE_SIZE,
      offset: offset.value,
      user_id: filters.user_id || undefined,
      status: filters.status || undefined,
      started_at: iso(filters.started_at),
      ended_at: iso(filters.ended_at),
    })
    items.value = result.items
    total.value = result.total
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

function search(): void {
  offset.value = 0
  void load()
}

function previous(): void {
  offset.value = Math.max(0, offset.value - PAGE_SIZE)
  void load()
}

function next(): void {
  if (offset.value + PAGE_SIZE >= total.value) return
  offset.value += PAGE_SIZE
  void load()
}

function formatTime(value: string): string {
  return new Date(value).toLocaleString()
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="page">
    <div class="page-head">
      <h1>审计日志</h1>
      <span class="muted">只读 · audit:read</span>
    </div>
    <p class="muted">审计行与业务事务同事务写入，应用层只读；本页不提供任何修改或删除操作。</p>

    <form class="filters" @submit.prevent="search">
      <label>
        用户 ID
        <input v-model.trim="filters.user_id" />
      </label>
      <label>
        状态
        <input v-model.trim="filters.status" placeholder="success / failed" />
      </label>
      <label>
        起始时间
        <input v-model="filters.started_at" type="datetime-local" />
      </label>
      <label>
        结束时间
        <input v-model="filters.ended_at" type="datetime-local" />
      </label>
      <div class="filter-actions">
        <button type="submit" :disabled="loading">查询</button>
      </div>
    </form>

    <ApiErrorAlert :error="error" context="加载审计日志" @retry="load" />
    <p v-if="loading && !items.length" class="muted">加载中…</p>
    <p v-else-if="!items.length && !error" class="empty">没有符合条件的审计记录。</p>

    <table v-else class="grid">
      <thead>
        <tr>
          <th>时间</th>
          <th>动作</th>
          <th>状态</th>
          <th>用户</th>
          <th>资源</th>
          <th>详情</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in items" :key="row.id">
          <td class="muted">{{ formatTime(row.occurred_at) }}</td>
          <td>
            <code>{{ row.action }}</code>
          </td>
          <td>{{ row.status }}</td>
          <td>
            <code class="small">{{ row.user_id || '—' }}</code>
          </td>
          <td>
            {{ row.resource_type || '—' }}
            <code v-if="row.resource_id" class="small">{{ row.resource_id }}</code>
          </td>
          <td>
            <code class="small">{{ JSON.stringify(row.detail) }}</code>
          </td>
        </tr>
      </tbody>
    </table>

    <div class="pager">
      <button type="button" class="secondary" :disabled="offset === 0 || loading" @click="previous">
        上一页
      </button>
      <span class="muted">
        {{ total ? offset + 1 : 0 }}–{{ Math.min(offset + PAGE_SIZE, total) }} / {{ total }}
      </span>
      <button
        type="button"
        class="secondary"
        :disabled="offset + PAGE_SIZE >= total || loading"
        @click="next"
      >
        下一页
      </button>
    </div>
  </section>
</template>

<style scoped>
.page {
  max-width: 1200px;
}
.page-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
}
.muted {
  color: var(--muted);
}
.filters {
  display: flex;
  gap: 0.8rem;
  flex-wrap: wrap;
  align-items: flex-end;
  margin: 1rem 0;
  font-size: 0.82rem;
}
.filters label {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
}
input {
  padding: 0.45rem 0.55rem;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
}
.empty {
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 1rem;
  color: var(--muted);
  text-align: center;
}
.grid {
  width: 100%;
  border-collapse: collapse;
  margin-top: 0.8rem;
  font-size: 0.85rem;
}
.grid th,
.grid td {
  text-align: left;
  padding: 0.5rem;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
.grid th {
  color: var(--muted);
  font-weight: 600;
  font-size: 0.76rem;
}
.small {
  font-size: 0.74rem;
  word-break: break-all;
}
.pager {
  display: flex;
  align-items: center;
  gap: 0.8rem;
  margin: 0.9rem 0;
}
button {
  padding: 0.42rem 0.9rem;
  border: none;
  border-radius: 8px;
  background: var(--primary);
  color: #fff;
  font: inherit;
  cursor: pointer;
}
button.secondary {
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--border);
}
button:disabled {
  opacity: 0.6;
  cursor: default;
}
code {
  font-family: 'Cascadia Code', 'Consolas', 'SFMono-Regular', monospace;
  font-size: 0.8rem;
}
</style>
