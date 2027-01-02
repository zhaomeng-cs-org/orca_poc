<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { RouterLink } from 'vue-router'

import {
  createSemanticModel,
  listDatasources,
  listSemanticModels,
  updateSemanticModel,
  type DatasourceRead,
  type SemanticModelCreate,
  type SemanticModelRead,
  type SemanticModelUpdate,
} from '@/api/admin'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import { DATASOURCE_READ, SEMANTIC_WRITE } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'
import { toUiError, type UiError } from '@/utils/adminErrors'

const auth = useAuthStore()
const permission = usePermissionStore()

const items = ref<SemanticModelRead[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref<UiError | null>(null)
const notice = ref('')

const datasources = ref<DatasourceRead[]>([])
const datasourceError = ref<UiError | null>(null)

const showForm = ref(false)
const editing = ref<SemanticModelRead | null>(null)
const saving = ref(false)
const formError = ref<UiError | null>(null)

const form = reactive({
  name: '',
  datasource_id: '',
  dialect: 'pg' as 'pg' | 'doris',
  schema_name: '',
  description: '',
  status: 'draft' as 'draft' | 'active' | 'archived',
})

const canWrite = () => permission.has(SEMANTIC_WRITE)
const canReadDatasources = () => permission.has(DATASOURCE_READ)

// Only datasources the server marks as query-available may be attached from
// the dropdown. An already-selected (now unavailable) one stays visible when
// editing, so saving an unrelated change never silently loses it.
const availableDatasources = computed(() =>
  datasources.value.filter((item) => item.query_available),
)
const selectableDatasources = computed(() => {
  if (!editing.value) return availableDatasources.value
  const current = datasources.value.find((item) => item.id === editing.value?.datasource_id)
  if (current && !current.query_available) {
    return [current, ...availableDatasources.value.filter((item) => item.id !== current.id)]
  }
  return availableDatasources.value
})
// With datasource:read but zero query-available rows there is nothing valid to
// submit; without datasource:read the free-UUID input stays available.
const canSubmitDatasource = computed(
  () => !canReadDatasources() || selectableDatasources.value.length > 0,
)

async function load(): Promise<void> {
  if (!auth.token) return
  loading.value = true
  error.value = null
  try {
    const result = await listSemanticModels(auth.token)
    items.value = result.items
    total.value = result.total
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

async function loadDatasources(): Promise<void> {
  if (!auth.token || !canReadDatasources()) return
  datasourceError.value = null
  try {
    const result = await listDatasources(auth.token, { limit: 200 })
    datasources.value = result.items
  } catch (cause) {
    datasourceError.value = toUiError(cause)
  }
}

function resetForm(): void {
  editing.value = null
  const preferred = availableDatasources.value[0]
  Object.assign(form, {
    name: '',
    datasource_id: preferred?.id ?? '',
    dialect: preferred?.dialect ?? 'pg',
    schema_name: '',
    description: '',
    status: 'draft',
  })
  formError.value = null
}

function openCreate(): void {
  resetForm()
  showForm.value = true
}

function openEdit(model: SemanticModelRead): void {
  resetForm()
  editing.value = model
  Object.assign(form, {
    name: model.name,
    datasource_id: model.datasource_id,
    dialect: model.dialect,
    schema_name: model.schema_name ?? '',
    description: model.description ?? '',
    status: model.status,
  })
  showForm.value = true
}

function createPayload(): SemanticModelCreate {
  return {
    name: form.name,
    datasource_id: form.datasource_id,
    dialect: form.dialect,
    schema_name: form.schema_name || null,
    description: form.description || null,
    status: form.status,
  }
}

function updatePayload(): SemanticModelUpdate {
  return {
    name: form.name,
    datasource_id: form.datasource_id,
    dialect: form.dialect,
    schema_name: form.schema_name || null,
    description: form.description || null,
    status: form.status,
  }
}

async function save(): Promise<void> {
  if (!auth.token || !canWrite()) return
  saving.value = true
  formError.value = null
  notice.value = ''
  try {
    if (editing.value) {
      await updateSemanticModel(auth.token, editing.value.id, updatePayload())
      notice.value = `模型 ${form.name} 已更新。`
    } else {
      await createSemanticModel(auth.token, createPayload())
      notice.value = `模型 ${form.name} 已创建。`
    }
    showForm.value = false
    resetForm()
    await load()
  } catch (cause) {
    formError.value = toUiError(cause)
  } finally {
    saving.value = false
  }
}

function datasourceLabel(id: string): string {
  const found = datasources.value.find((item) => item.id === id)
  return found ? `${found.name}（${found.code}）` : id
}

onMounted(async () => {
  await Promise.all([load(), loadDatasources()])
})
</script>

<template>
  <section class="page">
    <div class="page-head">
      <h1>语义层</h1>
      <button v-if="canWrite()" type="button" @click="openCreate">新建模型</button>
    </div>
    <p class="muted">模型下可管理表、字段与指标；导入、校验和关系图在模型详情页。</p>

    <ApiErrorAlert :error="datasourceError" context="加载数据源下拉" @retry="loadDatasources" />
    <p v-if="notice" class="notice">{{ notice }}</p>
    <ApiErrorAlert :error="error" context="加载语义模型" @retry="load" />

    <p v-if="loading" class="muted">加载中…</p>
    <p v-else-if="!items.length && !error" class="empty">
      暂无语义模型。{{ canWrite() ? '点击“新建模型”开始。' : '请联系管理员创建。' }}
    </p>

    <table v-else class="grid">
      <thead>
        <tr>
          <th>名称</th>
          <th>数据源</th>
          <th>方言</th>
          <th>状态</th>
          <th>版本</th>
          <th>更新时间</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="model in items" :key="model.id">
          <td>
            <RouterLink :to="`/admin/semantic/${model.id}`">{{ model.name }}</RouterLink>
            <div v-if="model.description" class="muted">{{ model.description }}</div>
          </td>
          <td>
            <code>{{ datasourceLabel(model.datasource_id) }}</code>
            <div v-if="model.schema_name" class="muted">schema: {{ model.schema_name }}</div>
          </td>
          <td>{{ model.dialect === 'pg' ? 'PostgreSQL' : 'Doris' }}</td>
          <td>
            <span class="badge" :class="model.status">{{ model.status }}</span>
          </td>
          <td>v{{ model.version }}</td>
          <td class="muted">{{ new Date(model.updated_at).toLocaleString() }}</td>
          <td class="actions">
            <RouterLink class="button-link" :to="`/admin/semantic/${model.id}`">详情</RouterLink>
            <button v-if="canWrite()" type="button" class="secondary" @click="openEdit(model)">
              编辑
            </button>
          </td>
        </tr>
      </tbody>
    </table>
    <p v-if="total > items.length" class="muted">
      共 {{ total }} 个，当前显示 {{ items.length }} 个。
    </p>

    <section v-if="showForm" class="card">
      <h2>{{ editing ? `编辑模型 ${editing.name}` : '新建语义模型' }}</h2>
      <form class="form" @submit.prevent="save">
        <label>
          名称
          <input v-model.trim="form.name" required maxlength="128" />
        </label>
        <label>
          数据源
          <span v-if="canReadDatasources()" class="muted"
            >只列出问数可用（query_available=true）的数据源；未校验或最近探测失败的不会出现。</span
          >
          <select v-if="selectableDatasources.length" v-model="form.datasource_id" required>
            <option v-for="item in selectableDatasources" :key="item.id" :value="item.id">
              {{ item.name }}（{{ item.code }} · {{ item.dialect }}）{{
                item.query_available ? '' : ' · 问数不可用'
              }}
            </option>
          </select>
          <input
            v-else-if="!canReadDatasources()"
            v-model.trim="form.datasource_id"
            required
            placeholder="数据源 UUID"
            title="当前账号无 datasource:read，无法加载下拉，请填写 UUID"
          />
          <p v-else class="muted">
            暂无问数可用数据源。请先在数据源页完成探测/验证（query_available=true）后再新建模型。
          </p>
        </label>
        <label>
          方言
          <select v-model="form.dialect">
            <option value="pg">PostgreSQL (pg)</option>
            <option value="doris">Doris</option>
          </select>
        </label>
        <label>
          Schema
          <input v-model.trim="form.schema_name" maxlength="128" />
          <small v-if="form.dialect === 'doris'">
            Doris 数据源如配置了库名限定，schema_name 需与数据源一致（选填）。
          </small>
        </label>
        <label>
          状态
          <select v-model="form.status">
            <option value="draft">draft</option>
            <option value="active">active</option>
            <option value="archived">archived</option>
          </select>
        </label>
        <label class="wide">
          描述
          <textarea v-model.trim="form.description" rows="2" maxlength="2000" />
        </label>
        <div class="form-actions wide">
          <button type="submit" :disabled="saving || !canSubmitDatasource">
            {{ saving ? '保存中…' : editing ? '保存修改' : '创建模型' }}
          </button>
          <button type="button" class="secondary" @click="showForm = false">取消</button>
        </div>
      </form>
      <ApiErrorAlert :error="formError" context="保存语义模型" />
    </section>
  </section>
</template>

<style scoped>
.page {
  max-width: 1100px;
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
.notice {
  border: 1px solid var(--primary);
  border-radius: 8px;
  padding: 0.5rem 0.75rem;
  font-size: 0.85rem;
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
  font-size: 0.86rem;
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
  font-size: 0.78rem;
}
.badge {
  display: inline-block;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0 7px;
  font-size: 0.72rem;
}
.badge.active {
  border-color: #16a34a;
  color: #15803d;
}
.badge.draft {
  border-color: #d97706;
  color: #b45309;
}
.actions {
  display: flex;
  gap: 0.35rem;
  align-items: center;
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
button.secondary,
.button-link {
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.35rem 0.7rem;
  text-decoration: none;
  font-size: 0.82rem;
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
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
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
}
</style>
