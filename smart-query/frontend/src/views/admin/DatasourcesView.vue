<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import {
  createDatasource,
  deleteDatasource,
  listDatasources,
  testDatasource,
  testUnsavedDatasource,
  updateDatasource,
  verifyDatasource,
  type DatasourceCreate,
  type DatasourceRead,
  type DatasourceTestRequest,
  type DatasourceUpdate,
  type ProbeResponse,
  type VerificationResponse,
} from '@/api/admin'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import { DATASOURCE_TEST, DATASOURCE_WRITE } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'
import { toUiError, type UiError } from '@/utils/adminErrors'

const auth = useAuthStore()
const permission = usePermissionStore()

const items = ref<DatasourceRead[]>([])
const total = ref(0)
const limit = ref(50)
const offset = ref(0)
const loading = ref(false)
const error = ref<UiError | null>(null)
const notice = ref('')

const showForm = ref(false)
const editing = ref<DatasourceRead | null>(null)
const saving = ref(false)
const formError = ref<UiError | null>(null)

const form = reactive({
  code: '',
  name: '',
  dialect: 'pg' as 'pg' | 'doris',
  host: '',
  port: 5432,
  database_name: '',
  schema_name: '',
  username: '',
  secret_ref: '',
  description: '',
})

const probingId = ref('')
const probeResult = ref<ProbeResponse | null>(null)
const probeError = ref<UiError | null>(null)
const probeRetryItem = ref<DatasourceRead | null>(null)
const verifyingId = ref('')
const verificationResult = ref<VerificationResponse | null>(null)
const verificationError = ref<UiError | null>(null)
const verificationRetryItem = ref<DatasourceRead | null>(null)
const verificationPanelOpen = ref(false)

const removing = ref<DatasourceRead | null>(null)
const deleting = ref(false)

const canWrite = () => permission.has(DATASOURCE_WRITE)
const canTest = () => permission.has(DATASOURCE_TEST)

const UNAVAILABLE_REASONS: Record<string, string> = {
  datasource_unverified: '未通过真实实例校验，问答不可用',
  datasource_probe_failed: '最近一次探测失败，问答不可用',
}

function unavailableLabel(reason: string | null | undefined): string {
  if (!reason) return ''
  return UNAVAILABLE_REASONS[reason] ?? reason
}

async function load(): Promise<void> {
  if (!auth.token) return
  loading.value = true
  error.value = null
  try {
    const result = await listDatasources(auth.token, {
      limit: limit.value,
      offset: offset.value,
    })
    items.value = result.items
    total.value = result.total
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

function resetForm(): void {
  editing.value = null
  Object.assign(form, {
    code: '',
    name: '',
    dialect: 'pg',
    host: '',
    port: 5432,
    database_name: '',
    schema_name: '',
    username: '',
    secret_ref: '',
    description: '',
  })
  formError.value = null
  probeResult.value = null
  probeError.value = null
  probeRetryItem.value = null
  verificationResult.value = null
  verificationError.value = null
  verificationRetryItem.value = null
  verificationPanelOpen.value = false
}

function openCreate(): void {
  resetForm()
  showForm.value = true
}

function openEdit(item: DatasourceRead): void {
  resetForm()
  editing.value = item
  Object.assign(form, {
    code: item.code,
    name: item.name,
    dialect: item.dialect,
    host: item.host,
    port: item.port,
    database_name: item.database_name,
    schema_name: item.schema_name ?? '',
    username: item.username,
    secret_ref: '',
    description: item.description ?? '',
  })
  showForm.value = true
}

function testPayload(): DatasourceTestRequest {
  return {
    dialect: form.dialect,
    host: form.host,
    port: Number(form.port),
    database_name: form.database_name,
    schema_name: form.schema_name || null,
    username: form.username,
    secret_ref: form.secret_ref || (editing.value?.secret_ref ?? ''),
  }
}

function createPayload(): DatasourceCreate {
  return {
    code: form.code,
    name: form.name,
    dialect: form.dialect,
    host: form.host,
    port: Number(form.port),
    database_name: form.database_name,
    schema_name: form.schema_name || null,
    username: form.username,
    secret_ref: form.secret_ref,
    description: form.description || null,
  }
}

function updatePayload(): DatasourceUpdate {
  return {
    ...createPayload(),
    // An empty field keeps the stored reference untouched.
    secret_ref: form.secret_ref || null,
  }
}

async function save(): Promise<void> {
  if (!auth.token || !canWrite()) return
  saving.value = true
  formError.value = null
  notice.value = ''
  try {
    if (editing.value) {
      await updateDatasource(auth.token, editing.value.id, updatePayload())
      notice.value = `数据源 ${form.code} 已更新。`
    } else {
      await createDatasource(auth.token, createPayload())
      notice.value = `数据源 ${form.code} 已创建。`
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

async function probeSaved(item: DatasourceRead): Promise<void> {
  if (!auth.token || !canTest()) return
  probingId.value = item.id
  probeRetryItem.value = item
  probeError.value = null
  probeResult.value = null
  try {
    probeResult.value = await testDatasource(auth.token, item.id)
    await load()
  } catch (cause) {
    probeError.value = toUiError(cause)
  } finally {
    probingId.value = ''
  }
}

async function probeForm(): Promise<void> {
  if (!auth.token || !canTest()) return
  probingId.value = 'form'
  probeRetryItem.value = null
  probeError.value = null
  probeResult.value = null
  try {
    // Always probe the values currently in the form, including an unsaved
    // secret_ref replacement; a saved datasource's stored ref is the fallback.
    probeResult.value = await testUnsavedDatasource(auth.token, testPayload())
  } catch (cause) {
    probeError.value = toUiError(cause)
  } finally {
    probingId.value = ''
  }
}

function retryProbe(): void {
  if (probeRetryItem.value) void probeSaved(probeRetryItem.value)
  else void probeForm()
}

async function verifySaved(item: DatasourceRead): Promise<void> {
  if (!auth.token || !canWrite()) return
  verifyingId.value = item.id
  verificationRetryItem.value = item
  verificationError.value = null
  verificationResult.value = null
  verificationPanelOpen.value = true
  try {
    verificationResult.value = await verifyDatasource(auth.token, item.id)
    await load()
  } catch (cause) {
    verificationError.value = toUiError(cause)
  } finally {
    verifyingId.value = ''
  }
}

function retryVerification(): void {
  if (verificationRetryItem.value) void verifySaved(verificationRetryItem.value)
}

function verificationLabel(item: DatasourceRead): string {
  if (item.verification_status === 'verified') {
    return item.verified_at ? `已验证（${new Date(item.verified_at).toLocaleString()}）` : '已验证'
  }
  return '未验证'
}

async function confirmDelete(): Promise<void> {
  if (!auth.token || !removing.value || !canWrite()) return
  deleting.value = true
  try {
    await deleteDatasource(auth.token, removing.value.id)
    notice.value = `数据源 ${removing.value.code} 已删除。`
    removing.value = null
    await load()
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    deleting.value = false
  }
}

function prevPage(): void {
  offset.value = Math.max(0, offset.value - limit.value)
  void load()
}

function nextPage(): void {
  if (offset.value + limit.value >= total.value) return
  offset.value += limit.value
  void load()
}

onMounted(load)
</script>

<template>
  <section class="page">
    <div class="page-head">
      <h1>数据源管理</h1>
      <button v-if="canWrite()" type="button" @click="openCreate">新建数据源</button>
    </div>
    <p class="muted">
      密码只以 <code>secret_ref</code>（env:VAR 或 k8s-file:/path）引用，接口永不返回明文。
    </p>

    <p v-if="notice" class="notice">{{ notice }}</p>
    <ApiErrorAlert :error="error" context="加载数据源" @retry="load" />

    <p v-if="loading" class="muted">加载中…</p>
    <p v-else-if="!items.length && !error" class="empty">
      还没有数据源。{{ canWrite() ? '点击“新建数据源”开始配置。' : '请联系管理员创建。' }}
    </p>

    <table v-else class="grid">
      <thead>
        <tr>
          <th>代码 / 名称</th>
          <th>方言</th>
          <th>连接</th>
          <th>secret_ref</th>
          <th>校验</th>
          <th>问数可用</th>
          <th>探测状态</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in items" :key="item.id">
          <td>
            <code>{{ item.code }}</code>
            <div class="muted">{{ item.name }}</div>
          </td>
          <td>
            <span class="badge dialect">{{ item.dialect === 'pg' ? 'PostgreSQL' : 'Doris' }}</span>
          </td>
          <td>
            <div>{{ item.host }}:{{ item.port }}/{{ item.database_name }}</div>
            <div v-if="item.schema_name" class="muted">schema: {{ item.schema_name }}</div>
          </td>
          <td>
            <span class="badge configured">已配置</span>
            <code class="ref">{{ item.secret_ref }}</code>
          </td>
          <td>
            <span class="badge" :class="item.verification_status">
              {{ verificationLabel(item) }}
            </span>
            <div
              v-if="!item.query_available && item.verification_status !== 'verified'"
              class="muted"
            >
              验证通过前不可用于问数
            </div>
          </td>
          <td>
            <span class="badge" :class="item.query_available ? 'ok' : 'failed'">
              {{ item.query_available ? '可用' : '不可用' }}
            </span>
            <div v-if="item.unavailable_reason" class="muted">
              {{ unavailableLabel(item.unavailable_reason) }}
            </div>
          </td>
          <td>
            <span class="badge" :class="item.status">{{ item.status }}</span>
            <div v-if="item.last_tested_at" class="muted">
              {{ new Date(item.last_tested_at).toLocaleString() }}
            </div>
          </td>
          <td class="actions">
            <button
              v-if="canTest()"
              type="button"
              class="secondary"
              :disabled="probingId === item.id"
              @click="probeSaved(item)"
            >
              {{ probingId === item.id ? '探测中…' : '只读探测' }}
            </button>
            <button
              v-if="canWrite()"
              type="button"
              class="secondary"
              :disabled="verifyingId === item.id"
              @click="verifySaved(item)"
            >
              {{ verifyingId === item.id ? '验证中…' : '验证' }}
            </button>
            <button v-if="canWrite()" type="button" class="secondary" @click="openEdit(item)">
              编辑
            </button>
            <button v-if="canWrite()" type="button" class="danger" @click="removing = item">
              删除
            </button>
          </td>
        </tr>
      </tbody>
    </table>

    <p v-if="total > limit" class="pager">
      <button type="button" class="secondary" :disabled="offset === 0" @click="prevPage">
        上一页
      </button>
      <span class="muted"
        >{{ offset + 1 }}–{{ Math.min(offset + limit, total) }} / {{ total }}</span
      >
      <button type="button" class="secondary" :disabled="offset + limit >= total" @click="nextPage">
        下一页
      </button>
    </p>

    <section v-if="probeResult || probeError" class="probe">
      <h3>探测结果</h3>
      <ApiErrorAlert :error="probeError" context="只读探测" @retry="retryProbe" />
      <dl v-if="probeResult" class="probe-grid">
        <div>
          <dt>ok</dt>
          <dd>
            <span class="badge" :class="probeResult.ok ? 'ok' : 'failed'">
              {{ probeResult.ok ? 'true' : 'false' }}
            </span>
          </dd>
        </div>
        <div>
          <dt>latency_ms</dt>
          <dd>{{ probeResult.latency_ms }}</dd>
        </div>
        <div>
          <dt>server_version</dt>
          <dd>
            <code>{{ probeResult.server_version }}</code>
          </dd>
        </div>
        <div>
          <dt>probe.select_ok</dt>
          <dd>{{ probeResult.probe.select_ok }}</dd>
        </div>
        <div>
          <dt>probe.write_rejected</dt>
          <dd>{{ probeResult.probe.write_rejected }}</dd>
        </div>
        <div>
          <dt>probe.tx_readonly</dt>
          <dd>{{ probeResult.probe.tx_readonly }}</dd>
        </div>
      </dl>
    </section>

    <section
      v-if="verificationPanelOpen && (verificationResult || verificationError)"
      class="probe"
    >
      <h3>验证结果（五项 smoke）</h3>
      <ApiErrorAlert :error="verificationError" context="数据源验证" @retry="retryVerification" />
      <template v-if="verificationResult">
        <p>
          <span class="badge" :class="verificationResult.verification_status">
            {{ verificationResult.verification_status === 'verified' ? '已验证' : '未验证' }}
          </span>
          <span v-if="verificationResult.verified_at" class="muted">
            （{{ new Date(verificationResult.verified_at).toLocaleString() }}）
          </span>
        </p>
        <p
          v-if="verificationResult.failed_keys && verificationResult.failed_keys.length"
          class="muted"
        >
          未通过/跳过：{{ verificationResult.failed_keys.join('、') }}
        </p>
        <ul class="checks">
          <li v-for="check in verificationResult.checks" :key="check.key">
            <span class="badge" :class="check.status">{{ check.status }}</span>
            <code>{{ check.label }}</code>
            <span v-if="check.note" class="muted">— {{ check.note }}</span>
          </li>
        </ul>
      </template>
    </section>

    <section v-if="showForm" class="card">
      <h2>{{ editing ? `编辑数据源 ${editing.code}` : '新建数据源' }}</h2>
      <p v-if="editing" class="configured-line">
        secret 状态：<span class="badge configured">已配置</span>
        <code>{{ editing.secret_ref }}</code>（不回显明文；留空即保持不变）
      </p>
      <form class="form" @submit.prevent="save">
        <label>
          代码
          <input v-model.trim="form.code" required pattern="^[a-z][a-z0-9_-]{1,63}$" />
          <small>小写字母开头，可含数字、下划线、连字符，2–64 字符。</small>
        </label>
        <label>
          名称
          <input v-model.trim="form.name" required maxlength="128" />
        </label>
        <label>
          方言
          <select v-model="form.dialect">
            <option value="pg">PostgreSQL (pg)</option>
            <option value="doris">Doris</option>
          </select>
        </label>
        <label>
          主机
          <input v-model.trim="form.host" required maxlength="255" />
        </label>
        <label>
          端口
          <input v-model.number="form.port" type="number" min="1" max="65535" required />
        </label>
        <label>
          数据库名
          <input v-model.trim="form.database_name" required maxlength="128" />
        </label>
        <label>
          Schema
          <input v-model.trim="form.schema_name" maxlength="128" />
        </label>
        <label>
          用户名
          <input v-model.trim="form.username" required maxlength="128" />
        </label>
        <label>
          secret_ref
          <input
            v-model.trim="form.secret_ref"
            :required="!editing"
            maxlength="255"
            placeholder="env:SMQ_DATASOURCE_MAIN"
          />
          <small
            >填引用（如 env:VAR 或 k8s-file:/path），不是密码本身；只接受 secret
            引用，不接收明文密码。{{ editing ? '留空保持当前引用。' : '' }}</small
          >
        </label>
        <label class="wide">
          描述
          <textarea v-model.trim="form.description" rows="2" maxlength="512" />
        </label>

        <div class="form-actions wide">
          <button type="submit" :disabled="saving">
            {{ saving ? '保存中…' : editing ? '保存修改' : '创建' }}
          </button>
          <button
            v-if="canTest()"
            type="button"
            class="secondary"
            :disabled="probingId === 'form'"
            @click="probeForm"
          >
            只读探测
          </button>
          <button type="button" class="secondary" @click="showForm = false">取消</button>
        </div>
      </form>
      <ApiErrorAlert :error="formError" context="保存数据源" />
    </section>

    <section v-if="removing" class="card danger-card">
      <h2>删除数据源</h2>
      <p>
        确认删除 <code>{{ removing.code }}</code>（{{
          removing.name
        }}）？仍被语义模型引用的数据源会被拒绝。
      </p>
      <div class="form-actions">
        <button type="button" class="danger" :disabled="deleting" @click="confirmDelete">
          {{ deleting ? '删除中…' : '确认删除' }}
        </button>
        <button type="button" class="secondary" @click="removing = null">取消</button>
      </div>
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
.badge.verified,
.badge.ok {
  border-color: #16a34a;
  color: #15803d;
}
.badge.unverified,
.badge.unknown {
  border-color: #d97706;
  color: #b45309;
}
.badge.failed {
  border-color: #ef4444;
  color: #b91c1c;
}
.badge.configured {
  border-color: var(--primary);
  color: var(--primary);
}
.ref {
  margin-left: 0.3rem;
  font-size: 0.76rem;
  word-break: break-all;
}
.actions {
  display: flex;
  flex-wrap: wrap;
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
button.danger {
  background: #dc2626;
}
button:disabled {
  opacity: 0.6;
  cursor: default;
}
.pager {
  display: flex;
  gap: 0.7rem;
  align-items: center;
  margin-top: 0.7rem;
}
.probe,
.card {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  padding: 0.9rem;
  margin-top: 1rem;
}
.probe-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 0.5rem;
  margin: 0;
}
.probe-grid div {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 0.4rem 0.6rem;
}
dt {
  color: var(--muted);
  font-size: 0.75rem;
}
dd {
  margin: 0.2rem 0 0;
  font-size: 0.85rem;
}
.configured-line {
  font-size: 0.85rem;
}
.checks {
  list-style: none;
  margin: 0.6rem 0 0;
  padding: 0;
  display: grid;
  gap: 0.3rem;
}
.checks li {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.82rem;
}
.badge.pass {
  border-color: #16a34a;
  color: #15803d;
}
.badge.skipped {
  border-color: #d97706;
  color: #b45309;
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
small {
  color: var(--muted);
  font-size: 0.72rem;
}
.form-actions {
  display: flex;
  gap: 0.5rem;
}
.danger-card {
  border-color: #ef4444;
}
</style>
