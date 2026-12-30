<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'

import {
  createMetric,
  getSemanticModel,
  importSemantic,
  listMetrics,
  listTables,
  modelGraph,
  updateMetric,
  validateModel,
  type GraphResponse,
  type ImportJsonBody,
  type ImportResponse,
  type MetricCreate,
  type MetricRead,
  type MetricUpdate,
  type SemanticModelRead,
  type TableRead,
  type ValidationIssue,
  type ValidationResponse,
} from '@/api/admin'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import SemanticGraph from '@/components/SemanticGraph.vue'
import ValidationIssueList from '@/components/ValidationIssueList.vue'
import { METRIC_WRITE, SEMANTIC_WRITE } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'
import {
  describeImportError,
  toUiError,
  type ImportErrorView,
  type UiError,
} from '@/utils/adminErrors'

const route = useRoute()
const auth = useAuthStore()
const permission = usePermissionStore()

const modelId = computed(() => {
  const value = route.params.modelId
  return typeof value === 'string' ? value : ''
})

const model = ref<SemanticModelRead | null>(null)
const tables = ref<TableRead[]>([])
const metrics = ref<MetricRead[]>([])

const loading = ref(false)
const error = ref<UiError | null>(null)
const tableError = ref<UiError | null>(null)
const metricError = ref<UiError | null>(null)

type TabKey = 'tables' | 'metrics' | 'import' | 'validate' | 'graph'

const tab = ref<TabKey>('tables')
const tabs = computed<{ key: TabKey; label: string }[]>(() => [
  { key: 'tables', label: `表（${tables.value.length}）` },
  { key: 'metrics', label: `指标（${metrics.value.length}）` },
  { key: 'import', label: '导入' },
  { key: 'validate', label: '校验' },
  { key: 'graph', label: '关系图' },
])

const canImport = () => permission.has(SEMANTIC_WRITE)
const canWriteMetric = () => permission.has(METRIC_WRITE)

// --- metric editor ---------------------------------------------------------
const metricFormOpen = ref(false)
const editingMetric = ref<MetricRead | null>(null)
const metricSaving = ref(false)
const metricFormError = ref<UiError | null>(null)

const metricForm = reactive({
  code: '',
  name: '',
  expression_sql: '',
  aggregation: '',
  time_column: '',
  status: 'draft' as 'draft' | 'approved' | 'deprecated',
  calibre_note: '',
  synonyms: '',
  format_unit: '',
  format_decimals: '',
  owner_id: '',
  parent_metric_id: '',
})

function resetMetricForm(): void {
  editingMetric.value = null
  Object.assign(metricForm, {
    code: '',
    name: '',
    expression_sql: '',
    aggregation: '',
    time_column: '',
    status: 'draft',
    calibre_note: '',
    synonyms: '',
    format_unit: '',
    format_decimals: '',
    owner_id: '',
    parent_metric_id: '',
  })
  metricFormError.value = null
}

function openMetricCreate(): void {
  resetMetricForm()
  metricFormOpen.value = true
}

function openMetricEdit(metric: MetricRead): void {
  resetMetricForm()
  editingMetric.value = metric
  Object.assign(metricForm, {
    code: metric.code,
    name: metric.name,
    expression_sql: metric.expression_sql,
    aggregation: metric.aggregation ?? '',
    time_column: metric.time_column ?? '',
    status: metric.status,
    calibre_note: metric.calibre_note ?? '',
    synonyms: metric.synonyms.join(', '),
    format_unit: metric.format?.unit ?? '',
    format_decimals:
      metric.format?.decimals !== null && metric.format?.decimals !== undefined
        ? String(metric.format.decimals)
        : '',
    owner_id: metric.owner_id ?? '',
    parent_metric_id: metric.parent_metric_id ?? '',
  })
  metricFormOpen.value = true
}

function metricPayload(): MetricCreate {
  const decimals = metricForm.format_decimals.trim()
  const format =
    metricForm.format_unit || decimals
      ? {
          unit: metricForm.format_unit || null,
          decimals: decimals ? Number(decimals) : null,
        }
      : null
  return {
    code: metricForm.code,
    name: metricForm.name,
    expression_sql: metricForm.expression_sql,
    aggregation: metricForm.aggregation || null,
    time_column: metricForm.time_column || null,
    status: metricForm.status,
    calibre_note: metricForm.calibre_note || null,
    synonyms: metricForm.synonyms
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean),
    format,
    owner_id: metricForm.owner_id || null,
    parent_metric_id: metricForm.parent_metric_id || null,
    // MetricCreate defaults version to 1; the edit path omits it.
    version: editingMetric.value?.version ?? 1,
  }
}

function metricUpdatePayload(): MetricUpdate {
  const {
    code,
    name,
    expression_sql,
    aggregation,
    time_column,
    status,
    calibre_note,
    synonyms,
    format,
    owner_id,
    parent_metric_id,
  } = metricPayload()
  return {
    code,
    name,
    expression_sql,
    aggregation,
    time_column,
    status,
    calibre_note,
    synonyms,
    format,
    owner_id,
    parent_metric_id,
  }
}

async function saveMetric(): Promise<void> {
  if (!auth.token || !model.value || !canWriteMetric()) return
  metricSaving.value = true
  metricFormError.value = null
  try {
    if (editingMetric.value) {
      await updateMetric(auth.token, editingMetric.value.id, metricUpdatePayload())
    } else {
      await createMetric(auth.token, model.value.id, metricPayload())
    }
    metricFormOpen.value = false
    resetMetricForm()
    await loadMetrics()
  } catch (cause) {
    metricFormError.value = toUiError(cause)
  } finally {
    metricSaving.value = false
  }
}

// --- import ----------------------------------------------------------------
const importMode = ref<'multipart' | 'json'>('multipart')
const importFile = ref<File | null>(null)
const importDryRun = ref(true)
const importing = ref(false)
const importError = ref<UiError | null>(null)
const importResult = ref<ImportResponse | null>(null)
const importFormat = ref<'yaml' | 'csv'>('yaml')
const importYaml = ref('')
const importCsvTables = ref('')
const importCsvColumns = ref('')
const importCsvMetrics = ref('')

const importErrorView = computed<ImportErrorView | null>(() =>
  importError.value ? describeImportError(importError.value) : null,
)

// ImportResponse arrays are optional in the contract; the UI always renders
// them as lists so the template never branches on undefined.
const importCreated = computed(() => importResult.value?.created ?? [])
const importUpdated = computed(() => importResult.value?.updated ?? [])
const importUnchanged = computed(() => importResult.value?.unchanged ?? [])
const importIssues = computed(() => importResult.value?.errors ?? [])
const importWarnings = computed(() => importResult.value?.warnings ?? [])

function onFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  importFile.value = input.files?.[0] ?? null
}

async function runImport(): Promise<void> {
  if (!auth.token || !model.value || !canImport()) return
  importing.value = true
  importError.value = null
  importResult.value = null
  try {
    if (importMode.value === 'multipart') {
      if (!importFile.value) {
        importError.value = {
          code: 'SMQ-COMMON-422',
          message: '请选择一个 .yaml/.yml/.csv 文件',
          traceId: '',
          details: {},
          status: 422,
        }
        return
      }
      importResult.value = await importSemantic(auth.token, model.value.id, {
        file: importFile.value,
        dryRun: importDryRun.value,
      })
    } else {
      const body: ImportJsonBody = {
        format: importFormat.value,
        dry_run: importDryRun.value,
        content: importFormat.value === 'yaml' ? importYaml.value : null,
        tables: importFormat.value === 'csv' ? importCsvTables.value : null,
        columns: importFormat.value === 'csv' ? importCsvColumns.value : null,
        metrics: importFormat.value === 'csv' ? importCsvMetrics.value : null,
      }
      importResult.value = await importSemantic(auth.token, model.value.id, { json: body })
    }
    if (importResult.value.applied) {
      await Promise.all([loadTables(), loadMetrics()])
    }
  } catch (cause) {
    importError.value = toUiError(cause)
  } finally {
    importing.value = false
  }
}

// --- validate / graph ------------------------------------------------------
const validating = ref(false)
const validationError = ref<UiError | null>(null)
const validation = ref<ValidationResponse | null>(null)

const graphLoading = ref(false)
const graphError = ref<UiError | null>(null)
const graph = ref<GraphResponse | null>(null)

const validationErrors = computed<ValidationIssue[]>(() => validation.value?.errors ?? [])
const validationWarnings = computed<ValidationIssue[]>(() => validation.value?.warnings ?? [])

async function runValidate(): Promise<void> {
  if (!auth.token || !model.value) return
  validating.value = true
  validationError.value = null
  try {
    validation.value = await validateModel(auth.token, model.value.id)
  } catch (cause) {
    validationError.value = toUiError(cause)
  } finally {
    validating.value = false
  }
}

async function loadGraph(): Promise<void> {
  if (!auth.token || !model.value) return
  graphLoading.value = true
  graphError.value = null
  try {
    graph.value = await modelGraph(auth.token, model.value.id)
  } catch (cause) {
    graphError.value = toUiError(cause)
  } finally {
    graphLoading.value = false
  }
}

watch(tab, (value) => {
  if (value === 'graph' && !graph.value) void loadGraph()
  if (value === 'validate' && !validation.value) void runValidate()
})

// --- loading ---------------------------------------------------------------
async function loadModel(): Promise<void> {
  if (!auth.token || !modelId.value) return
  loading.value = true
  error.value = null
  try {
    model.value = await getSemanticModel(auth.token, modelId.value)
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

async function loadTables(): Promise<void> {
  if (!auth.token || !modelId.value) return
  tableError.value = null
  try {
    tables.value = (await listTables(auth.token, modelId.value, { limit: 200 })).items
  } catch (cause) {
    tableError.value = toUiError(cause)
  }
}

async function loadMetrics(): Promise<void> {
  if (!auth.token || !modelId.value) return
  metricError.value = null
  try {
    metrics.value = (await listMetrics(auth.token, modelId.value, { limit: 200 })).items
  } catch (cause) {
    metricError.value = toUiError(cause)
  }
}

async function reloadAll(): Promise<void> {
  await Promise.all([loadModel(), loadTables(), loadMetrics()])
}

onMounted(reloadAll)
</script>

<template>
  <section class="page">
    <p class="breadcrumb">
      <RouterLink to="/admin/semantic">语义层</RouterLink> / {{ model?.name ?? modelId }}
    </p>

    <ApiErrorAlert :error="error" context="加载语义模型" @retry="reloadAll" />
    <p v-if="loading" class="muted">加载中…</p>

    <template v-if="model">
      <div class="page-head">
        <div>
          <h1>{{ model.name }}</h1>
          <p class="muted">
            数据源 <code>{{ model.datasource_id }}</code> · 方言 {{ model.dialect }} · schema
            {{ model.schema_name || '默认' }} · 状态 {{ model.status }} · v{{ model.version }}
          </p>
          <p v-if="model.description" class="muted">{{ model.description }}</p>
        </div>
        <button type="button" class="secondary" @click="reloadAll">刷新</button>
      </div>

      <nav class="tabs">
        <button
          v-for="item in tabs"
          :key="item.key"
          type="button"
          :class="['tab', { active: tab === item.key }]"
          @click="tab = item.key"
        >
          {{ item.label }}
        </button>
      </nav>

      <!-- tables -->
      <section v-if="tab === 'tables'" class="panel">
        <ApiErrorAlert :error="tableError" context="加载表" @retry="loadTables" />
        <p v-if="!tables.length && !tableError" class="empty">该模型暂无表。</p>
        <table v-else class="grid">
          <thead>
            <tr>
              <th>物理表</th>
              <th>业务名</th>
              <th>粒度</th>
              <th>主键</th>
              <th>可见</th>
              <th>租户过滤列</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="table in tables" :key="table.id">
              <td>
                <code>{{ table.table_name }}</code>
              </td>
              <td>{{ table.business_name }}</td>
              <td>{{ table.grain || '—' }}</td>
              <td>{{ table.pk_columns.join(', ') || '—' }}</td>
              <td>{{ table.is_visible ? '是' : '否' }}</td>
              <td>{{ table.tenant_filter_column || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <!-- metrics -->
      <section v-if="tab === 'metrics'" class="panel">
        <div class="panel-head">
          <h2>指标</h2>
          <button v-if="canWriteMetric()" type="button" @click="openMetricCreate">新建指标</button>
        </div>
        <ApiErrorAlert :error="metricError" context="加载指标" @retry="loadMetrics" />
        <p v-if="!metrics.length && !metricError" class="empty">该模型暂无指标。</p>
        <table v-else class="grid">
          <thead>
            <tr>
              <th>代码 / 名称</th>
              <th>状态</th>
              <th>聚合</th>
              <th>表达式</th>
              <th>版本</th>
              <th>治理</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="metric in metrics" :key="metric.id">
              <td>
                <code>{{ metric.code }}</code>
                <div class="muted">{{ metric.name }}</div>
              </td>
              <td>
                <span class="badge" :class="metric.status">{{ metric.status }}</span>
              </td>
              <td>{{ metric.aggregation || '—' }}</td>
              <td>
                <code class="sql">{{ metric.expression_sql }}</code>
              </td>
              <td>v{{ metric.version }}</td>
              <td>
                <span class="badge" :class="metric.owner_id ? 'ok' : 'warn'">
                  owner {{ metric.owner_id ? '已设' : '缺失' }}
                </span>
                <span class="badge" :class="metric.calibre_note ? 'ok' : 'warn'">
                  calibre {{ metric.calibre_note ? '已填' : '缺失' }}
                </span>
              </td>
              <td class="actions">
                <button
                  v-if="canWriteMetric()"
                  type="button"
                  class="secondary"
                  @click="openMetricEdit(metric)"
                >
                  编辑
                </button>
              </td>
            </tr>
          </tbody>
        </table>

        <section v-if="metricFormOpen" class="card">
          <h3>{{ editingMetric ? `编辑指标 ${editingMetric.code}` : '新建指标' }}</h3>
          <form class="form" @submit.prevent="saveMetric">
            <label>
              代码
              <input v-model.trim="metricForm.code" required maxlength="128" />
            </label>
            <label>
              名称
              <input v-model.trim="metricForm.name" required maxlength="128" />
            </label>
            <label>
              聚合
              <input
                v-model.trim="metricForm.aggregation"
                maxlength="32"
                placeholder="sum/avg/..."
              />
            </label>
            <label>
              时间列
              <input v-model.trim="metricForm.time_column" maxlength="255" />
            </label>
            <label>
              状态
              <select v-model="metricForm.status">
                <option value="draft">draft</option>
                <option value="approved">approved</option>
                <option value="deprecated">deprecated</option>
              </select>
            </label>
            <label>
              格式单位
              <input v-model.trim="metricForm.format_unit" maxlength="32" placeholder="%" />
            </label>
            <label>
              小数位
              <input v-model.trim="metricForm.format_decimals" type="number" min="0" max="12" />
            </label>
            <label>
              owner_id
              <input v-model.trim="metricForm.owner_id" placeholder="UUID（门禁 gate_4 要求）" />
            </label>
            <label>
              parent_metric_id
              <input v-model.trim="metricForm.parent_metric_id" placeholder="UUID（可选）" />
            </label>
            <label class="wide">
              表达式 SQL
              <textarea
                v-model.trim="metricForm.expression_sql"
                rows="3"
                required
                maxlength="4000"
              />
            </label>
            <label class="wide">
              同义词（逗号分隔）
              <input v-model.trim="metricForm.synonyms" />
            </label>
            <label class="wide">
              口径说明 calibre_note
              <textarea v-model.trim="metricForm.calibre_note" rows="2" maxlength="4000" />
            </label>
            <div class="form-actions wide">
              <button type="submit" :disabled="metricSaving">
                {{ metricSaving ? '保存中…' : editingMetric ? '保存修改' : '创建指标' }}
              </button>
              <button type="button" class="secondary" @click="metricFormOpen = false">取消</button>
            </div>
          </form>
          <ApiErrorAlert :error="metricFormError" context="保存指标" />
        </section>
      </section>

      <!-- import -->
      <section v-if="tab === 'import'" class="panel">
        <h2>YAML / CSV 导入</h2>
        <p class="muted">
          multipart 与 JSON 使用同一 URL（<code>/semantic-models/{id}/import</code>）。默认
          dry_run，仅预览不写入；关闭后才会应用。
        </p>
        <p v-if="!canImport()" class="empty">当前账号缺少 semantic:write，不能导入。</p>
        <template v-else>
          <div class="mode">
            <label>
              <input v-model="importMode" type="radio" value="multipart" /> 文件上传（multipart）
            </label>
            <label> <input v-model="importMode" type="radio" value="json" /> JSON 文本 </label>
            <label class="dry">
              <input v-model="importDryRun" type="checkbox" /> dry_run（仅校验）
            </label>
          </div>

          <div v-if="importMode === 'multipart'" class="upload">
            <input type="file" accept=".yaml,.yml,.csv" @change="onFileChange" />
            <span class="muted">上限 5 MiB；扩展名与 part Content-Type 必须一致。</span>
          </div>
          <div v-else class="json-form">
            <label>
              格式
              <select v-model="importFormat">
                <option value="yaml">YAML</option>
                <option value="csv">CSV（tables/columns/metrics）</option>
              </select>
            </label>
            <template v-if="importFormat === 'yaml'">
              <label class="wide">
                YAML 内容
                <textarea v-model="importYaml" rows="8" placeholder="model: ..." />
              </label>
            </template>
            <template v-else>
              <label class="wide">
                tables.csv
                <textarea v-model="importCsvTables" rows="4" />
              </label>
              <label class="wide">
                columns.csv
                <textarea v-model="importCsvColumns" rows="4" />
              </label>
              <label class="wide">
                metrics.csv
                <textarea v-model="importCsvMetrics" rows="4" />
              </label>
            </template>
          </div>

          <div class="form-actions">
            <button type="button" :disabled="importing" @click="runImport">
              {{ importing ? '导入中…' : importDryRun ? '校验（dry_run）' : '导入并应用' }}
            </button>
          </div>

          <section v-if="importErrorView" class="import-error">
            <h3>
              {{ importErrorView.title }}
              <span class="muted">trace_id: {{ importError?.traceId }}</span>
            </h3>
            <p>{{ importError?.message }}</p>
            <p>{{ importErrorView.hint }}</p>
            <p v-if="Object.keys(importErrorView.extra).length" class="muted">
              详情：<code>{{ JSON.stringify(importErrorView.extra) }}</code>
            </p>
            <ul v-if="importErrorView.fieldErrors.length" class="fields">
              <li v-for="item in importErrorView.fieldErrors" :key="item.field">
                <code>{{ item.field }}</code>: {{ item.message }}
              </li>
            </ul>
            <ValidationIssueList :issues="importErrorView.issues" title="导入错误" />
            <button type="button" class="secondary" @click="runImport">重试</button>
          </section>

          <section v-if="importResult" class="import-result">
            <h3>
              导入结果
              <span class="badge" :class="importResult.applied ? 'ok' : 'warn'">
                {{ importResult.dry_run ? 'dry_run' : importResult.applied ? '已应用' : '未应用' }}
              </span>
            </h3>
            <p class="muted">
              新建 {{ importCreated.length }} · 更新 {{ importUpdated.length }} · 未变
              {{ importUnchanged.length }} · 错误 {{ importIssues.length }} · 警告
              {{ importWarnings.length }}
            </p>
            <ul v-if="importCreated.length" class="chips">
              <li v-for="item in importCreated" :key="`${item.kind}-${item.key}`">
                <span class="badge">{{ item.kind }}</span> <code>{{ item.key }}</code>
              </li>
            </ul>
            <ValidationIssueList :issues="importIssues" title="导入错误" />
            <ValidationIssueList :issues="importWarnings" title="导入警告" />
          </section>
        </template>
      </section>

      <!-- validate -->
      <section v-if="tab === 'validate'" class="panel">
        <div class="panel-head">
          <h2>模型校验</h2>
          <button type="button" :disabled="validating" @click="runValidate">
            {{ validating ? '校验中…' : '重新校验' }}
          </button>
        </div>
        <ApiErrorAlert :error="validationError" context="校验模型" @retry="runValidate" />
        <template v-if="validation">
          <p>
            <span class="badge" :class="validationErrors.length ? 'fail' : 'ok'">
              {{ validationErrors.length ? '未通过' : '通过' }}
            </span>
            错误 {{ validationErrors.length }} 条，警告 {{ validationWarnings.length }} 条。
          </p>
          <ValidationIssueList :issues="validationErrors" title="错误" />
          <ValidationIssueList :issues="validationWarnings" title="警告" />
        </template>
      </section>

      <!-- graph -->
      <section v-if="tab === 'graph'" class="panel">
        <div class="panel-head">
          <h2>关系图</h2>
          <button type="button" class="secondary" :disabled="graphLoading" @click="loadGraph">
            {{ graphLoading ? '加载中…' : '重新加载' }}
          </button>
        </div>
        <ApiErrorAlert :error="graphError" context="加载关系图" @retry="loadGraph" />
        <SemanticGraph v-if="graph" :graph="graph" />
      </section>
    </template>
  </section>
</template>

<style scoped>
.page {
  max-width: 1150px;
}
.breadcrumb {
  font-size: 0.82rem;
  color: var(--muted);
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
.tabs {
  display: flex;
  gap: 0.35rem;
  flex-wrap: wrap;
  margin: 0.9rem 0;
  border-bottom: 1px solid var(--border);
  padding-bottom: 0.5rem;
}
.tab {
  background: none;
  border: 1px solid transparent;
  color: var(--muted);
}
.tab.active {
  color: var(--primary);
  border-color: var(--border);
  background: var(--surface);
}
.panel {
  margin-top: 0.8rem;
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
.sql {
  font-size: 0.74rem;
  display: inline-block;
  max-width: 320px;
  word-break: break-all;
}
.badge {
  display: inline-block;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0 7px;
  font-size: 0.7rem;
  margin-right: 0.2rem;
}
.badge.ok,
.badge.approved {
  border-color: #16a34a;
  color: #15803d;
}
.badge.warn,
.badge.draft {
  border-color: #d97706;
  color: #b45309;
}
.badge.fail {
  border-color: #ef4444;
  color: #b91c1c;
}
.actions {
  display: flex;
  gap: 0.3rem;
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
.card {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  padding: 0.9rem;
  margin-top: 1rem;
}
.form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 0.7rem;
}
.form label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.82rem;
}
.form .wide {
  grid-column: 1 / -1;
}
input,
select,
textarea {
  padding: 0.45rem 0.55rem;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
  color: var(--text);
  font: inherit;
}
.form-actions {
  display: flex;
  gap: 0.5rem;
  margin-top: 0.6rem;
}
.mode {
  display: flex;
  gap: 1rem;
  flex-wrap: wrap;
  align-items: center;
  margin: 0.6rem 0;
  font-size: 0.85rem;
}
.mode .dry {
  margin-left: auto;
}
.upload {
  display: flex;
  gap: 0.6rem;
  align-items: center;
  flex-wrap: wrap;
  font-size: 0.82rem;
}
.json-form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 0.6rem;
}
.json-form label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.82rem;
}
.json-form .wide {
  grid-column: 1 / -1;
}
.import-error {
  border: 1px solid #ef4444;
  border-radius: 8px;
  padding: 0.7rem 0.9rem;
  margin-top: 0.8rem;
}
.import-result {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.7rem 0.9rem;
  margin-top: 0.8rem;
}
.fields {
  margin: 0.3rem 0;
  padding-left: 1.1rem;
  font-size: 0.8rem;
}
.chips {
  list-style: none;
  padding: 0;
  margin: 0.3rem 0;
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  font-size: 0.8rem;
}
</style>
