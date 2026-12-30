<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { SSE_EVENTS } from '@/api/generated/sse'
import { ApiError } from '@/api/client'
import { createSession, createExport, listTurns, type TurnList } from '@/api/query'
import ErrorPanel from '@/components/ErrorPanel.vue'
import ResultsTable from '@/components/ResultsTable.vue'
import SqlBlock from '@/components/SqlBlock.vue'
import SvgBarChart from '@/components/SvgBarChart.vue'
import SvgLineChart from '@/components/SvgLineChart.vue'
import SvgPieChart from '@/components/SvgPieChart.vue'
import { useTurnStream, type ClientError } from '@/composables/useTurnStream'
import { QUERY_EXPORT, SESSION_READ_SELF } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'
import type { ChartPoint } from '@/types/chart'

const auth = useAuthStore()
const permission = usePermissionStore()
const router = useRouter()
const { current, isStreaming, isStale, submit, cancel } = useTurnStream()

const input = ref('')
const sessionId = ref<string | null>(null)
const sessionLoading = ref(false)
const sessionError = ref<ClientError | null>(null)
const notice = ref('')
const clock = ref(Date.now())
const historyOpen = ref(false)
const history = ref<TurnList | null>(null)
const historyError = ref('')
const exporting = ref(false)
const exportError = ref('')
const downloadUrl = ref('')

interface PendingClarification {
  question: string
  field: string
  options: string[]
}
const pendingClarification = ref<PendingClarification | null>(null)
const lastRun = ref<{ question: string; clarification: string | null } | null>(null)

let clockTimer: ReturnType<typeof setInterval> | null = null

const elapsedSeconds = computed(() => {
  const turn = current.value
  if (!turn || turn.status !== 'streaming') return 0
  return Math.max(0, Math.floor((clock.value - turn.startedAt) / 1000))
})

const chartSpec = computed(() => current.value?.chartSpec ?? null)
const rowsPreview = computed(() => current.value?.rowsPreview ?? null)
const chartType = computed(() => chartSpec.value?.chart_type ?? 'table')
const showSvgChart = computed(() => ['bar', 'line', 'pie'].includes(chartType.value))

function seriesPoints(seriesIndex: number): ChartPoint[] {
  const spec = chartSpec.value
  const preview = rowsPreview.value
  const series = spec?.series[seriesIndex]
  if (!spec || !series) return []
  const xIndex =
    preview && spec.x ? preview.columns.findIndex((column) => column.name === spec.x) : -1
  return series.data.map((value, index) => {
    const row = preview?.rows[index]
    const label =
      xIndex >= 0 && row && row[xIndex] !== null && row[xIndex] !== undefined
        ? String(row[xIndex])
        : String(index + 1)
    const numeric = typeof value === 'number' ? value : Number(value)
    return { label, value: Number.isFinite(numeric) ? numeric : null }
  })
}

function toClientError(cause: unknown): ClientError {
  if (cause instanceof ApiError) {
    return {
      code: cause.code,
      message: cause.message,
      traceId: cause.traceId,
      details: cause.details,
      status: cause.status,
    }
  }
  return {
    code: 'SMQ-CLIENT-NETWORK',
    message: cause instanceof Error ? cause.message : '网络错误',
    traceId: '',
    details: {},
    status: 0,
  }
}

async function ensureSession(): Promise<string | null> {
  if (sessionId.value !== null) return sessionId.value
  if (!auth.token) return null
  sessionLoading.value = true
  try {
    const result = await createSession(auth.token)
    sessionId.value = result.session_id
    sessionError.value = null
    return result.session_id
  } catch (cause) {
    sessionError.value = toClientError(cause)
    return null
  } finally {
    sessionLoading.value = false
  }
}

async function onAsk(): Promise<void> {
  const text = input.value.trim()
  if (text === '' || isStreaming.value) return
  downloadUrl.value = ''
  exportError.value = ''
  const sid = await ensureSession()
  if (sid === null) return
  const pending = pendingClarification.value
  const question = pending ? pending.question : text
  const clarification = pending ? text : null
  lastRun.value = { question, clarification }
  await submit(sid, question, clarification)
  const turn = current.value
  if (turn?.status === 'clarify' && turn.clarify) {
    pendingClarification.value = {
      question,
      field: turn.clarify.field,
      options: turn.clarify.options,
    }
    // Prefill the next input so the answer is one edit away.
    input.value = turn.clarify.options[0] ?? ''
  } else {
    pendingClarification.value = null
    if (turn?.status === 'done') input.value = ''
  }
}

async function retryLast(): Promise<void> {
  const run = lastRun.value
  const sid = await ensureSession()
  if (!run || sid === null) return
  downloadUrl.value = ''
  exportError.value = ''
  await submit(sid, run.question, run.clarification)
}

/** Export uses only the turn id; the server resolves and re-guards the SQL. */
async function onExport(): Promise<void> {
  const turn = current.value
  if (!turn?.turnId || turn.status !== 'done' || exporting.value) return
  exporting.value = true
  exportError.value = ''
  downloadUrl.value = ''
  try {
    const result = await createExport(auth.token ?? '', {
      turn_id: turn.turnId,
      format: 'csv',
      page_size: 1000,
    })
    if (result.download_url) {
      downloadUrl.value = result.download_url
    } else {
      exportError.value = `导出任务 ${result.status}，请稍后重试`
    }
  } catch (cause) {
    exportError.value =
      cause instanceof ApiError ? `${cause.code}: ${cause.message}` : '导出失败，请稍后重试'
  } finally {
    exporting.value = false
  }
}

function chooseOption(option: string): void {
  input.value = option
}

function clearClarification(): void {
  pendingClarification.value = null
  input.value = ''
}

async function refreshAuth(): Promise<void> {
  const ok = await auth.refreshSession()
  if (!ok) {
    await router.push('/login')
    return
  }
  await auth.loadPermissions().catch(() => undefined)
  notice.value = '登录态与权限已刷新，请重新提交。'
  sessionError.value = null
  if (sessionId.value === null) await ensureSession()
}

async function toggleHistory(): Promise<void> {
  historyOpen.value = !historyOpen.value
  if (!historyOpen.value || sessionId.value === null || !auth.token) return
  try {
    history.value = await listTurns(auth.token, sessionId.value)
    historyError.value = ''
  } catch (cause) {
    historyError.value =
      cause instanceof ApiError ? `${cause.code}: ${cause.message}` : '加载历史失败'
  }
}

onMounted(async () => {
  clockTimer = setInterval(() => {
    clock.value = Date.now()
  }, 1_000)
  const before = permission.fingerprint
  try {
    await auth.loadPermissions()
  } catch {
    // The route guard already forced a login redirect if this failed hard.
  }
  if (before && permission.fingerprint && before !== permission.fingerprint) {
    notice.value = '权限指纹已变化，本页权限已刷新。'
  }
  await ensureSession()
})

onBeforeUnmount(() => {
  cancel()
  if (clockTimer !== null) clearInterval(clockTimer)
})
</script>

<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h1>智能问数</h1>
        <p class="muted">
          {{
            sessionId
              ? `会话 ${sessionId.slice(0, 8)}…`
              : sessionLoading
                ? '正在创建会话…'
                : '尚未连接'
          }}
        </p>
      </div>
      <div class="head-actions">
        <button
          v-if="permission.has(SESSION_READ_SELF)"
          type="button"
          class="secondary"
          @click="toggleHistory"
        >
          {{ historyOpen ? '收起历史' : '会话历史' }}
        </button>
        <button v-if="isStreaming" type="button" class="secondary" @click="cancel()">取消</button>
      </div>
    </header>

    <p v-if="notice" class="notice">{{ notice }}</p>

    <ErrorPanel
      v-if="sessionError"
      :error="sessionError"
      @retry="ensureSession"
      @refresh-auth="refreshAuth"
    />

    <section v-if="historyOpen" class="history">
      <p v-if="historyError" class="error-text">{{ historyError }}</p>
      <ul v-else-if="history && history.items.length">
        <li v-for="turn in history.items" :key="turn.id">
          <span class="history-status">{{ turn.status }}</span>
          <span class="history-question">{{ turn.question }}</span>
          <span class="history-meta">{{ turn.latency_ms ? `${turn.latency_ms} ms` : '' }}</span>
        </li>
      </ul>
      <p v-else class="muted">暂无历史轮次。</p>
    </section>

    <form class="ask" @submit.prevent="onAsk">
      <label class="sr-only" for="question">问题</label>
      <textarea
        id="question"
        v-model="input"
        rows="3"
        :placeholder="
          pendingClarification
            ? `请补充：${pendingClarification.question}`
            : '用中文提问，例如：最近 30 天各渠道销售额是多少？'
        "
        :disabled="isStreaming"
      />
      <div class="ask-actions">
        <span v-if="pendingClarification" class="clarify-hint">
          正在澄清字段 <code>{{ pendingClarification.field }}</code>
          <button type="button" class="link" @click="clearClarification">放弃澄清</button>
        </span>
        <button type="submit" :disabled="isStreaming || input.trim() === ''">
          {{
            isStreaming ? `执行中… ${elapsedSeconds}s` : pendingClarification ? '提交补充' : '提问'
          }}
        </button>
      </div>
    </form>

    <p v-if="isStale" class="stale">
      可能已断线：超过 3 个心跳周期（45 秒）没有收到任何事件。可取消后重新提问。
    </p>

    <article v-if="current" class="turn" :class="current.status">
      <header class="turn-head">
        <span class="turn-status">{{ current.status }}</span>
        <span class="turn-question">{{ current.question }}</span>
        <span v-if="current.done" class="turn-meta">{{ current.done.latency_ms }} ms</span>
        <button
          v-if="current.status === 'done' && current.turnId && permission.has(QUERY_EXPORT)"
          type="button"
          class="secondary"
          :disabled="exporting"
          @click="onExport"
        >
          {{ exporting ? '导出中…' : '导出 CSV' }}
        </button>
      </header>

      <section v-if="current.intent" class="block">
        <h3>意图</h3>
        <p>
          <code>{{ current.intent.intent }}</code>
          <span class="muted">置信度 {{ (current.intent.confidence * 100).toFixed(0) }}%</span>
        </p>
      </section>

      <section v-if="current.semanticHits" class="block">
        <h3>命中</h3>
        <p class="chips">
          <span v-for="table in current.semanticHits.tables" :key="table.id" class="chip">
            表 {{ table.name }}
          </span>
          <span v-for="metric in current.semanticHits.metrics" :key="metric.code" class="chip">
            指标 {{ metric.name }}
          </span>
          <span v-for="column in current.semanticHits.columns" :key="column" class="chip">
            字段 {{ column }}
          </span>
        </p>
      </section>

      <SqlBlock
        v-if="current.sqlDraft"
        title="SQL 草稿"
        :sql="current.sqlDraft.sql"
        :dialect="current.sqlDraft.dialect"
      />

      <SqlBlock
        v-if="current.sqlChecked"
        title="改写后 SQL"
        :sql="current.sqlChecked.sql_rewritten"
        :policies="current.sqlChecked.applied_policies"
        :warnings="current.sqlChecked.warnings"
      />

      <section v-if="current.chartSpec && showSvgChart" class="block">
        <h3>
          图表 <span class="muted">（{{ chartSpec?.reason }}）</span>
        </h3>
        <template v-if="chartType === 'pie'">
          <SvgPieChart :points="seriesPoints(0)" />
          <p v-if="(chartSpec?.series.length ?? 0) > 1" class="muted">
            饼图仅展示第一个度量（{{ chartSpec?.series[0]?.name }}）。
          </p>
        </template>
        <template v-else>
          <div v-if="(chartSpec?.series.length ?? 0) === 0" class="series">
            <SvgBarChart v-if="chartType === 'bar'" :points="[]" />
            <SvgLineChart v-else :points="[]" />
          </div>
          <div
            v-for="(series, index) in chartSpec?.series ?? []"
            :key="`series-${index}`"
            class="series"
          >
            <h4>{{ series.name }}</h4>
            <SvgBarChart v-if="chartType === 'bar'" :points="seriesPoints(index)" />
            <SvgLineChart v-else :points="seriesPoints(index)" />
          </div>
        </template>
      </section>

      <ResultsTable
        v-if="current.rowsPreview"
        :columns="current.rowsPreview.columns"
        :rows="current.rowsPreview.rows"
        :row-count="current.rowsPreview.row_count"
        :truncated="current.rowsPreview.truncated"
      />

      <p v-if="downloadUrl" class="export">
        <a :href="downloadUrl" target="_blank" rel="noopener">下载 CSV</a>
      </p>
      <p v-if="exportError" class="error-text">{{ exportError }}</p>

      <section v-if="current.clarify" class="clarify">
        <h3>需要澄清</h3>
        <p>{{ current.clarify.question }}</p>
        <div v-if="current.clarify.options.length" class="clarify-options">
          <button
            v-for="option in current.clarify.options"
            :key="option"
            type="button"
            class="secondary"
            @click="chooseOption(option)"
          >
            {{ option }}
          </button>
        </div>
      </section>

      <p v-if="current.status === 'cancelled'" class="muted">
        本轮已取消；断连轮次不会再自动重放。
      </p>

      <p v-if="current.done" class="muted">
        完成，共 {{ current.eventNames.length }} 个事件{{
          current.done.usage && Object.keys(current.done.usage).length ? '，已记录用量' : ''
        }}。
      </p>

      <ErrorPanel
        v-if="current.streamError || current.clientError || current.protocolError"
        :error="current.clientError"
        :stream-error="current.streamError"
        :protocol-error="current.protocolError"
        @retry="retryLast"
        @refresh-auth="refreshAuth"
      />
    </article>

    <p class="muted hint">
      事件名与顺序来自 docs/openapi/sse.json；终态 {{ SSE_EVENTS.done }} / {{ SSE_EVENTS.error }} /
      {{ SSE_EVENTS.clarify }} 后立即关流。
    </p>
  </section>
</template>

<style scoped>
.page {
  max-width: 960px;
}
.page-head {
  display: flex;
  justify-content: space-between;
  gap: 1rem;
  align-items: flex-start;
}
.head-actions {
  display: flex;
  gap: 0.5rem;
}
.muted {
  color: var(--muted);
}
.notice {
  border: 1px solid var(--primary);
  border-radius: 8px;
  padding: 0.5rem 0.75rem;
  font-size: 0.85rem;
}
.ask {
  margin: 1rem 0;
}
textarea {
  width: 100%;
  padding: 0.7rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  font: inherit;
  resize: vertical;
}
.ask-actions {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 0.5rem;
}
button {
  padding: 0.5rem 1rem;
  border: none;
  border-radius: 8px;
  background: var(--primary);
  color: #fff;
  font: inherit;
  cursor: pointer;
}
button:disabled {
  opacity: 0.6;
  cursor: default;
}
button.secondary {
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--border);
}
button.link {
  background: none;
  color: var(--primary);
  padding: 0 0.3rem;
  text-decoration: underline;
}
.clarify-hint {
  font-size: 0.82rem;
  color: var(--muted);
}
.stale {
  border: 1px solid #d97706;
  color: #b45309;
  border-radius: 8px;
  padding: 0.5rem 0.75rem;
  font-size: 0.85rem;
}
.turn {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 0.9rem;
  background: var(--surface);
  display: flex;
  flex-direction: column;
  gap: 0.8rem;
}
.turn.protocol_error {
  border-color: #ef4444;
  box-shadow: 0 0 0 1px rgba(239, 68, 68, 0.35);
}
.turn-head {
  display: flex;
  gap: 0.6rem;
  align-items: baseline;
}
.turn-status {
  font-size: 0.72rem;
  text-transform: uppercase;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 1px 6px;
  color: var(--muted);
}
.turn-question {
  font-weight: 600;
}
.turn-meta {
  margin-left: auto;
  color: var(--muted);
  font-size: 0.8rem;
}
.block h3,
.series h4 {
  font-size: 0.9rem;
  margin: 0 0 0.35rem;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
}
.chip {
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 1px 8px;
  font-size: 0.78rem;
}
.clarify {
  border: 1px solid #d97706;
  border-radius: 8px;
  padding: 0.6rem 0.8rem;
}
.clarify-options {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
}
.history {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.6rem;
}
.history ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.history li {
  display: flex;
  gap: 0.6rem;
  padding: 0.25rem 0;
  font-size: 0.84rem;
}
.history-status {
  color: var(--muted);
}
.history-meta {
  margin-left: auto;
  color: var(--muted);
}
.error-text {
  color: #b91c1c;
}
.hint {
  font-size: 0.75rem;
  margin-top: 1rem;
}
.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
}
</style>
