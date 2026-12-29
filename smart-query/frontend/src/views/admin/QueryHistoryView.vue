<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  getQueryHistory,
  listQueryHistory,
  type QueryHistoryDetail,
  type QueryHistoryItem,
} from '@/api/admin'
import { createExport, type ExportCreate } from '@/api/query'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import SqlBlock from '@/components/SqlBlock.vue'
import { AUDIT_READ, QUERY_EXPORT } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'
import { toUiError, type UiError } from '@/utils/adminErrors'

const auth = useAuthStore()
const permission = usePermissionStore()

const canReadAll = computed(() => permission.has(AUDIT_READ))
const canExport = computed(() => permission.has(QUERY_EXPORT))

const items = ref<QueryHistoryItem[]>([])
const nextCursor = ref<string | null>(null)
const loading = ref(false)
const error = ref<UiError | null>(null)

// Keyset paging only moves forward. "回到第一页" clears the stack, which is
// also what a filter change does.
const filters = reactive({
  user_id: '',
  datasource_id: '',
  status: '',
  started_at: '',
  ended_at: '',
  keyword: '',
})

function iso(value: string): string | undefined {
  if (!value) return undefined
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString()
}

function params(cursor?: string) {
  return {
    limit: 20,
    cursor,
    user_id: canReadAll.value ? filters.user_id || undefined : undefined,
    datasource_id: filters.datasource_id || undefined,
    status: filters.status || undefined,
    started_at: iso(filters.started_at),
    ended_at: iso(filters.ended_at),
    keyword: filters.keyword.trim() || undefined,
  }
}

async function load(): Promise<void> {
  if (!auth.token) return
  loading.value = true
  error.value = null
  try {
    const result = await listQueryHistory(auth.token, params())
    items.value = result.items
    nextCursor.value = result.next_cursor
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

async function loadMore(): Promise<void> {
  if (!auth.token || !nextCursor.value) return
  loading.value = true
  error.value = null
  try {
    const result = await listQueryHistory(auth.token, params(nextCursor.value))
    items.value = [...items.value, ...result.items]
    nextCursor.value = result.next_cursor
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

function resetAndLoad(): void {
  nextCursor.value = null
  void load()
}

function clearFilters(): void {
  filters.user_id = ''
  filters.datasource_id = ''
  filters.status = ''
  filters.started_at = ''
  filters.ended_at = ''
  filters.keyword = ''
  resetAndLoad()
}

// --- detail ---------------------------------------------------------------
const detail = ref<QueryHistoryDetail | null>(null)
const detailLoading = ref(false)
const detailError = ref<UiError | null>(null)

async function openDetail(turnId: string): Promise<void> {
  if (!auth.token) return
  detailLoading.value = true
  detailError.value = null
  detail.value = null
  exportResult.value = ''
  exportError.value = null
  try {
    detail.value = await getQueryHistory(auth.token, turnId)
  } catch (cause) {
    detailError.value = toUiError(cause)
  } finally {
    detailLoading.value = false
  }
}

function closeDetail(): void {
  detail.value = null
  detailError.value = null
}

function statusTone(status: string): string {
  if (status === 'ok') return 'ok'
  if (status === 'blocked') return 'blocked'
  if (status === 'clarify') return 'clarify'
  return 'failed'
}

function formatTime(value: string | null | undefined): string {
  return value ? new Date(value).toLocaleString() : '—'
}

// --- export (reuses the existing endpoint; only turn_id is sent) -----------
const exporting = ref(false)
const exportResult = ref('')
const exportError = ref<UiError | null>(null)

const exportBlockedReason = computed(() => {
  if (!detail.value) return ''
  if (detail.value.status !== 'ok') {
    return `只有成功执行的轮次才能导出（当前状态：${detail.value.status}）。`
  }
  return ''
})

async function exportTurn(): Promise<void> {
  if (!auth.token || !detail.value) return
  exporting.value = true
  exportError.value = null
  exportResult.value = ''
  try {
    // Only the turn id is sent; the server resolves the guarded SQL and the
    // CSV defaults itself. Client-supplied SQL is neither accepted nor needed.
    const body = { turn_id: detail.value.turn_id } as ExportCreate
    const launch = await createExport(auth.token, body)
    exportResult.value =
      launch.status === 'succeeded'
        ? `导出完成，${launch.bytes} 字节。`
        : `导出任务已提交（${launch.status}，${launch.task_id}）。`
  } catch (cause) {
    exportError.value = toUiError(cause)
  } finally {
    exporting.value = false
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="page">
    <div class="page-head">
      <h1>历史问答</h1>
      <span class="muted">只读审计数据 · 不提供删除或修改入口</span>
    </div>
    <p class="muted">
      列表按 <code>(created_at, id)</code> 键集分页，越翻越稳定；无
      <code>audit:read</code> 时后端强制只返回本人会话，前端过滤不作为安全边界。
    </p>

    <form class="filters" @submit.prevent="resetAndLoad">
      <label v-if="canReadAll">
        用户 ID
        <input v-model.trim="filters.user_id" placeholder="全部用户" />
      </label>
      <label>
        数据源 ID
        <input v-model.trim="filters.datasource_id" />
      </label>
      <label>
        状态
        <select v-model="filters.status">
          <option value="">全部</option>
          <option value="ok">ok</option>
          <option value="blocked">blocked</option>
          <option value="failed">failed</option>
          <option value="clarify">clarify</option>
        </select>
      </label>
      <label>
        起始时间
        <input v-model="filters.started_at" type="datetime-local" />
      </label>
      <label>
        结束时间
        <input v-model="filters.ended_at" type="datetime-local" />
      </label>
      <label>
        关键词
        <input v-model.trim="filters.keyword" placeholder="匹配问题文本" />
      </label>
      <div class="filter-actions">
        <button type="submit" :disabled="loading">查询</button>
        <button type="button" class="secondary" @click="clearFilters">清空</button>
      </div>
    </form>

    <ApiErrorAlert :error="error" context="加载历史问答" @retry="resetAndLoad" />
    <p v-if="loading && !items.length" class="muted">加载中…</p>
    <p v-else-if="!items.length && !error" class="empty">没有符合条件的历史轮次。</p>

    <table v-else class="grid">
      <thead>
        <tr>
          <th>时间</th>
          <th>问题</th>
          <th>状态</th>
          <th>轮次状态</th>
          <th>行数</th>
          <th>耗时</th>
          <th>错误码</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in items" :key="item.turn_id">
          <td class="muted">{{ formatTime(item.created_at) }}</td>
          <td class="question">{{ item.question }}</td>
          <td>
            <span class="badge" :class="statusTone(item.status)">{{ item.status }}</span>
          </td>
          <td class="muted">{{ item.turn_status }}</td>
          <td>{{ item.row_count ?? '—' }}</td>
          <td>{{ item.latency_ms != null ? `${item.latency_ms} ms` : '—' }}</td>
          <td>
            <code v-if="item.error_code">{{ item.error_code }}</code><span v-else>—</span>
          </td>
          <td>
            <button type="button" class="secondary" @click="openDetail(item.turn_id)">
              查看详情
            </button>
          </td>
        </tr>
      </tbody>
    </table>

    <div v-if="nextCursor" class="load-more">
      <button type="button" class="secondary" :disabled="loading" @click="loadMore">
        {{ loading ? '加载中…' : '下一页' }}
      </button>
    </div>

    <!-- detail drawer -->
    <section v-if="detailLoading || detail || detailError" class="drawer card">
      <div class="panel-head">
        <h2>轮次详情</h2>
        <button type="button" class="secondary" @click="closeDetail">关闭</button>
      </div>
      <ApiErrorAlert
        :error="detailError"
        context="加载详情"
        @retry="detail && openDetail(detail.turn_id)"
      />
      <p v-if="detailLoading" class="muted">加载中…</p>
      <template v-if="detail">
        <dl class="detail-grid">
          <div>
            <dt>问题</dt>
            <dd>{{ detail.question }}</dd>
          </div>
          <div>
            <dt>状态</dt>
            <dd>
              <span class="badge" :class="statusTone(detail.status)">{{ detail.status }}</span>
              <span class="muted"> / turn {{ detail.turn_status }}</span>
            </dd>
          </div>
          <div>
            <dt>错误码</dt>
            <dd>
              <code>{{ detail.error_code || '—' }}</code>
            </dd>
          </div>
          <div>
            <dt>trace</dt>
            <dd>
              <code>{{ JSON.stringify(detail.trace) }}</code>
            </dd>
          </div>
          <div>
            <dt>耗时 / 行数</dt>
            <dd>
              {{ detail.duration_ms != null ? `${detail.duration_ms} ms` : '—' }} /
              {{ detail.row_count ?? '—' }}
            </dd>
          </div>
          <div>
            <dt>命中指标</dt>
            <dd>{{ detail.metrics.length ? detail.metrics.join(', ') : '—' }}</dd>
          </div>
          <div>
            <dt>命中表</dt>
            <dd>{{ detail.tables.length ? detail.tables.join(', ') : '—' }}</dd>
          </div>
        </dl>

        <p v-if="detail.sql_redacted" class="redaction-note">
          SQL 中的内联字符串字面量已替换为 <code>?</code>，避免把具体值暴露给更宽的读者。
        </p>

        <div class="sql-pair">
          <SqlBlock title="原始 SQL（模型输出）" :sql="detail.draft_sql || '（无）'" />
          <SqlBlock title="改写后 SQL（实际执行）" :sql="detail.rewritten_sql || '（无）'" />
        </div>

        <section class="policies">
          <h3>applied_policies</h3>
          <ul v-if="detail.applied_policies.length">
            <li v-for="(policy, index) in detail.applied_policies" :key="index">
              <span class="policy-type">{{ policy.type }}</span>
              <code>{{ JSON.stringify(policy.detail) }}</code>
            </li>
          </ul>
          <p v-else class="muted">无策略记录。</p>
        </section>

        <section class="snapshot">
          <h3>权限快照</h3>
          <p class="at-turn">当时的权限（turn-time RBAC，不是当前权限）</p>
          <p>
            <span class="muted">perm_fp：</span><code>{{ detail.perm_fp || '—' }}</code>
          </p>
          <p>
            <span class="muted">role_snapshot：</span>
            <code>{{ JSON.stringify(detail.role_snapshot) }}</code>
          </p>
        </section>

        <section class="export">
          <h3>导出</h3>
          <p v-if="exportBlockedReason" class="muted">{{ exportBlockedReason }}</p>
          <template v-else>
            <button v-if="canExport" type="button" :disabled="exporting" @click="exportTurn">
              {{ exporting ? '导出中…' : '导出该轮结果' }}
            </button>
            <p v-else class="muted">需要 query:export 权限才能导出。</p>
          </template>
          <p v-if="exportResult" class="notice">{{ exportResult }}</p>
          <ApiErrorAlert :error="exportError" context="导出" />
        </section>
      </template>
    </section>
  </section>
</template>

<style scoped>
.page {
  max-width: 1200px;
}
.page-head,
.panel-head {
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
.filter-actions {
  display: flex;
  gap: 0.5rem;
}
input,
select {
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
.question {
  max-width: 320px;
  word-break: break-word;
}
.badge {
  display: inline-block;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0 7px;
  font-size: 0.72rem;
}
.badge.ok {
  border-color: #16a34a;
  color: #15803d;
}
.badge.blocked,
.badge.failed {
  border-color: #ef4444;
  color: #b91c1c;
}
.badge.clarify {
  border-color: #d97706;
  color: #b45309;
}
.load-more {
  margin: 0.8rem 0;
}
.card {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  padding: 0.9rem;
  margin: 1rem 0;
}
.detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 0.5rem;
  margin: 0.5rem 0;
}
.detail-grid div {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 0.4rem 0.6rem;
}
dt {
  color: var(--muted);
  font-size: 0.74rem;
}
dd {
  margin: 0.2rem 0 0;
  font-size: 0.84rem;
  word-break: break-word;
}
.sql-pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
  gap: 0.8rem;
  margin-top: 0.6rem;
}
.redaction-note {
  border: 1px solid #d97706;
  background: rgba(217, 119, 6, 0.08);
  border-radius: 6px;
  padding: 0.4rem 0.6rem;
  font-size: 0.8rem;
}
.policies ul {
  margin: 0.3rem 0 0;
  padding-left: 1.1rem;
  font-size: 0.82rem;
}
.policy-type {
  font-weight: 600;
  margin-right: 0.5rem;
}
.snapshot {
  border-left: 3px solid #d97706;
  padding-left: 0.7rem;
  margin-top: 0.8rem;
}
.at-turn {
  color: #b45309;
  font-weight: 600;
  font-size: 0.82rem;
  margin: 0.2rem 0;
}
.notice {
  border: 1px solid var(--primary);
  border-radius: 8px;
  padding: 0.5rem 0.75rem;
  font-size: 0.85rem;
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
  word-break: break-all;
}
</style>
