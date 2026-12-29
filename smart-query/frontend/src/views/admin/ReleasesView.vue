<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  createRelease,
  getActiveRelease,
  listReleases,
  listSemanticModels,
  publishRelease,
  rollbackRelease,
  type ActivationRead,
  type ReleaseCreate,
  type ReleasePublishRequest,
  type ReleasePublishResult,
  type ReleaseRead,
  type ReleaseRollbackResult,
  type SemanticModelRead,
} from '@/api/admin'
import { ApiError } from '@/api/client'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import GateReport from '@/components/GateReport.vue'
import { RELEASE_PUBLISH, RELEASE_ROLLBACK, SEMANTIC_READ } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'
import {
  conflictInfo,
  gateReport,
  shortHash,
  toUiError,
  type ConflictInfo,
  type UiError,
} from '@/utils/adminErrors'

const auth = useAuthStore()
const permission = usePermissionStore()

const releases = ref<ReleaseRead[]>([])
const total = ref(0)
const statusFilter = ref<'draft' | 'published' | 'archived' | ''>('draft')
const loading = ref(false)
const error = ref<UiError | null>(null)
const notice = ref('')

const models = ref<SemanticModelRead[]>([])
const modelsError = ref<UiError | null>(null)

const canPublish = () => permission.has(RELEASE_PUBLISH)
const canRollback = () => permission.has(RELEASE_ROLLBACK)
const canReadSemantic = () => permission.has(SEMANTIC_READ)

// --- create draft ----------------------------------------------------------
const createOpen = ref(false)
const creating = ref(false)
const createError = ref<UiError | null>(null)
const createForm = reactive({ description: '', modelIds: [] as string[], manualIds: '' })

// --- publish / activate ----------------------------------------------------
const publishTarget = ref<ReleaseRead | null>(null)
const publishing = ref(false)
const publishError = ref<UiError | null>(null)
const gateDetails = ref<Record<string, unknown> | null>(null)
const conflict = ref<ConflictInfo | null>(null)
const publishForm = reactive({
  target_type: 'tenant' as 'tenant' | 'group' | 'user',
  target_key: '',
  reason: '',
})
const publishResult = ref<ReleasePublishResult | null>(null)

const publishGates = computed(() =>
  publishResult.value?.gates ? gateReport({ gates: publishResult.value.gates }).summaries : [],
)
const publishWarnings = computed(() => publishResult.value?.warnings ?? [])

// --- rollback --------------------------------------------------------------
const rollbackTarget = ref<ReleaseRead | null>(null)
const rollingBack = ref(false)
const rollbackError = ref<UiError | null>(null)
const rollbackResult = ref<ReleaseRollbackResult | null>(null)
const rollbackForm = reactive({
  target_type: 'tenant' as 'tenant' | 'group' | 'user',
  target_key: '',
  reason: '',
})

const rollbackActivations = computed(() => rollbackResult.value?.activations ?? [])
const rollbackSkipped = computed(() => rollbackResult.value?.skipped ?? [])

// --- active release --------------------------------------------------------
const active = ref<ActivationRead | null>(null)
const activeError = ref<UiError | null>(null)
const activeNotSet = ref(false)
const activeLoading = ref(false)
const activeQuery = reactive({ target_type: 'tenant', target_key: '' })

async function load(): Promise<void> {
  if (!auth.token) return
  loading.value = true
  error.value = null
  try {
    const result = await listReleases(auth.token, {
      limit: 100,
      status: statusFilter.value || undefined,
    })
    releases.value = result.items
    total.value = result.total
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

async function loadModels(): Promise<void> {
  if (!auth.token || !canReadSemantic()) return
  modelsError.value = null
  try {
    models.value = (await listSemanticModels(auth.token, { limit: 200 })).items
  } catch (cause) {
    modelsError.value = toUiError(cause)
  }
}

async function loadActive(): Promise<void> {
  if (!auth.token) return
  activeLoading.value = true
  activeError.value = null
  activeNotSet.value = false
  try {
    active.value = await getActiveRelease(
      auth.token,
      activeQuery.target_type,
      activeQuery.target_key || undefined,
    )
  } catch (cause) {
    active.value = null
    const uiError = toUiError(cause)
    if (uiError.code === 'SMQ-REL-005') {
      activeNotSet.value = true
    } else {
      activeError.value = uiError
    }
  } finally {
    activeLoading.value = false
  }
}

function resetCreate(): void {
  createForm.description = ''
  createForm.modelIds = []
  createForm.manualIds = ''
  createError.value = null
}

function openCreate(): void {
  resetCreate()
  createOpen.value = true
}

function createPayload(): ReleaseCreate {
  let modelIds: string[] | null
  if (canReadSemantic()) {
    // No selection means "all models", matching model_ids: null.
    modelIds = createForm.modelIds.length ? createForm.modelIds : null
  } else {
    const ids = createForm.manualIds
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean)
    modelIds = ids.length ? ids : null
  }
  return { description: createForm.description || null, model_ids: modelIds }
}

async function submitCreate(): Promise<void> {
  if (!auth.token || !canPublish()) return
  creating.value = true
  createError.value = null
  try {
    const release = await createRelease(auth.token, createPayload())
    notice.value = `已创建发布草稿 v${release.version}，canonical hash ${shortHash(
      release.snapshot_hash,
    )}。`
    createOpen.value = false
    resetCreate()
    await load()
  } catch (cause) {
    createError.value = toUiError(cause)
  } finally {
    creating.value = false
  }
}

function openPublish(release: ReleaseRead): void {
  publishTarget.value = release
  publishError.value = null
  channelReset()
  publishResult.value = null
}

function channelReset(): void {
  gateDetails.value = null
  conflict.value = null
  publishForm.target_type = 'tenant'
  publishForm.target_key = ''
  publishForm.reason = ''
}

async function submitPublish(): Promise<void> {
  if (!auth.token || !publishTarget.value || !canPublish()) return
  publishing.value = true
  publishError.value = null
  gateDetails.value = null
  conflict.value = null
  publishResult.value = null
  const body: ReleasePublishRequest = {
    target_type: publishForm.target_type,
    target_key: publishForm.target_key || null,
    reason: publishForm.reason || null,
  }
  try {
    publishResult.value = await publishRelease(auth.token, publishTarget.value.id, body)
    notice.value = `发布 v${publishResult.value.release.version} 已发布并激活到 ${
      publishResult.value.activation.target_type
    }:${publishResult.value.activation.target_key}。`
    publishTarget.value = null
    await Promise.all([load(), loadActive()])
  } catch (cause) {
    if (cause instanceof ApiError) {
      if (cause.code === 'SMQ-REL-003') {
        // Every gate violation/warning is shown, not only the first.
        gateDetails.value = cause.details
      }
      if (cause.code === 'SMQ-REL-004') {
        conflict.value = conflictInfo(cause.details)
      }
    }
    publishError.value = toUiError(cause)
  } finally {
    publishing.value = false
  }
}

async function reloadAfterConflict(): Promise<void> {
  conflict.value = null
  publishError.value = null
  gateDetails.value = null
  await Promise.all([load(), loadActive()])
}

function openRollback(release: ReleaseRead): void {
  rollbackTarget.value = release
  rollbackError.value = null
  rollbackResult.value = null
  rollbackForm.target_type = 'tenant'
  rollbackForm.target_key = ''
  rollbackForm.reason = ''
}

async function submitRollback(): Promise<void> {
  if (!auth.token || !rollbackTarget.value || !canRollback()) return
  rollingBack.value = true
  rollbackError.value = null
  rollbackResult.value = null
  try {
    rollbackResult.value = await rollbackRelease(auth.token, rollbackTarget.value.id, {
      reason: rollbackForm.reason || null,
      targets: [
        {
          target_type: rollbackForm.target_type,
          target_key: rollbackForm.target_key || activeQuery.target_key || auth.tenant?.id || '',
        },
      ],
    })
    notice.value = `回滚完成：激活 ${rollbackActivations.value.length} 个目标，跳过 ${
      rollbackSkipped.value.length
    } 个。`
    await Promise.all([load(), loadActive()])
  } catch (cause) {
    rollbackError.value = toUiError(cause)
  } finally {
    rollingBack.value = false
  }
}

function targetLabel(type: string, key: string): string {
  if (type === 'tenant') return `租户 ${key}`
  if (type === 'group') return `角色组 ${key}`
  return `用户 ${key}`
}

onMounted(async () => {
  await Promise.all([load(), loadModels(), loadActive()])
})
</script>

<template>
  <section class="page">
    <div class="page-head">
      <h1>发布与门禁</h1>
      <div class="head-actions">
        <button v-if="canPublish()" type="button" @click="openCreate">创建发布草稿</button>
      </div>
    </div>
    <p class="muted">
      发布是不可变快照；publish 会在通过五类门禁后按 target 激活。门禁失败时一次性展示 resource /
      identifier / rule / message 全量清单。
    </p>

    <p v-if="notice" class="notice">{{ notice }}</p>

    <!-- active activation -->
    <section class="card active-card">
      <div class="panel-head">
        <h2>当前激活</h2>
        <button type="button" class="secondary" :disabled="activeLoading" @click="loadActive">
          {{ activeLoading ? '查询中…' : '重新加载' }}
        </button>
      </div>
      <div class="active-query">
        <label>
          target_type
          <select v-model="activeQuery.target_type">
            <option value="tenant">tenant</option>
            <option value="group">group</option>
            <option value="user">user</option>
          </select>
        </label>
        <label>
          target_key
          <input
            v-model.trim="activeQuery.target_key"
            :placeholder="
              activeQuery.target_type === 'tenant' ? '留空=当前租户' : '角色 code / 用户 id'
            "
          />
        </label>
      </div>
      <ApiErrorAlert :error="activeError" context="查询激活" @retry="loadActive" />
      <p v-if="activeNotSet" class="muted">该 target 尚无激活记录（SMQ-REL-005）。</p>
      <dl v-else-if="active" class="active-grid">
        <div>
          <dt>release</dt>
          <dd>
            <code>{{ active.release_id }}</code>
          </dd>
        </div>
        <div>
          <dt>target</dt>
          <dd>{{ targetLabel(active.target_type, active.target_key) }}</dd>
        </div>
        <div>
          <dt>激活时间</dt>
          <dd>{{ new Date(active.activated_at).toLocaleString() }}</dd>
        </div>
        <div>
          <dt>reason</dt>
          <dd>{{ active.reason || '—' }}</dd>
        </div>
      </dl>
    </section>

    <!-- release list -->
    <div class="filters">
      <label>
        状态
        <select v-model="statusFilter" @change="load">
          <option value="draft">draft</option>
          <option value="published">published</option>
          <option value="archived">archived</option>
          <option value="">全部</option>
        </select>
      </label>
      <span class="muted">共 {{ total }} 个</span>
    </div>

    <ApiErrorAlert :error="error" context="加载发布" @retry="load" />
    <p v-if="loading" class="muted">加载中…</p>
    <p v-else-if="!releases.length && !error" class="empty">
      没有符合条件的发布记录。{{ canPublish() ? '可点击“创建发布草稿”。' : '' }}
    </p>

    <table v-else class="grid">
      <thead>
        <tr>
          <th>版本</th>
          <th>状态</th>
          <th>快照版本</th>
          <th>canonical hash</th>
          <th>描述</th>
          <th>发布时间</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="release in releases" :key="release.id">
          <td>
            <strong>v{{ release.version }}</strong>
          </td>
          <td>
            <span class="badge" :class="release.status">{{ release.status }}</span>
          </td>
          <td class="versions">
            <div>semantic v{{ release.semantic_version }}</div>
            <div>agent v{{ release.agent_version }}</div>
            <div>prompt v{{ release.prompt_version }}</div>
          </td>
          <td>
            <code :title="release.snapshot_hash">{{ shortHash(release.snapshot_hash) }}</code>
          </td>
          <td>{{ release.description || '—' }}</td>
          <td class="muted">
            {{ release.published_at ? new Date(release.published_at).toLocaleString() : '—' }}
          </td>
          <td class="actions">
            <button
              v-if="canPublish() && release.status === 'draft'"
              type="button"
              @click="openPublish(release)"
            >
              发布并激活
            </button>
            <button
              v-if="canRollback() && release.status === 'published'"
              type="button"
              class="secondary"
              @click="openRollback(release)"
            >
              回滚
            </button>
            <span v-if="release.status === 'archived'" class="muted">不可变</span>
          </td>
        </tr>
      </tbody>
    </table>

    <!-- create draft -->
    <section v-if="createOpen" class="card">
      <h2>创建发布草稿</h2>
      <form class="form" @submit.prevent="submitCreate">
        <label class="wide">
          描述
          <textarea v-model.trim="createForm.description" rows="2" maxlength="2000" />
        </label>
        <div v-if="canReadSemantic()" class="wide">
          <p class="muted">选择纳入快照的模型；不选表示租户内全部模型。</p>
          <ApiErrorAlert :error="modelsError" context="加载模型" @retry="loadModels" />
          <div class="model-list">
            <label v-for="model in models" :key="model.id" class="check">
              <input v-model="createForm.modelIds" type="checkbox" :value="model.id" />
              {{ model.name }}（{{ model.status }}）
            </label>
          </div>
        </div>
        <label v-else class="wide">
          模型 ID（逗号分隔，留空=全部）
          <input v-model.trim="createForm.manualIds" />
        </label>
        <div class="form-actions wide">
          <button type="submit" :disabled="creating">{{ creating ? '创建中…' : '创建' }}</button>
          <button type="button" class="secondary" @click="createOpen = false">取消</button>
        </div>
      </form>
      <ApiErrorAlert :error="createError" context="创建发布" />
    </section>

    <!-- publish -->
    <section v-if="publishTarget" class="card">
      <h2>发布并激活 v{{ publishTarget.version }}</h2>
      <p class="muted">
        canonical hash：<code :title="publishTarget.snapshot_hash">{{
          publishTarget.snapshot_hash
        }}</code>
      </p>
      <form class="form" @submit.prevent="submitPublish">
        <label>
          target_type
          <select v-model="publishForm.target_type">
            <option value="tenant">tenant</option>
            <option value="group">group</option>
            <option value="user">user</option>
          </select>
        </label>
        <label>
          target_key
          <input
            v-model.trim="publishForm.target_key"
            :placeholder="
              publishForm.target_type === 'tenant' ? '留空=当前租户' : '角色 code / 用户 id'
            "
          />
        </label>
        <label class="wide">
          reason
          <input v-model.trim="publishForm.reason" maxlength="255" />
        </label>
        <div class="form-actions wide">
          <button type="submit" :disabled="publishing">
            {{ publishing ? '门禁检查中…' : '发布并激活' }}
          </button>
          <button type="button" class="secondary" @click="publishTarget = null">取消</button>
        </div>
      </form>

      <ApiErrorAlert :error="publishError" context="发布" @retry="submitPublish" />
      <GateReport v-if="gateDetails" :details="gateDetails" />

      <section v-if="conflict" class="conflict" role="alert">
        <h3>激活冲突（409 SMQ-REL-004）</h3>
        <p>同一 target 已被其他请求激活，请重新加载当前激活状态后再试。</p>
        <dl class="conflict-grid">
          <div>
            <dt>target_type</dt>
            <dd>{{ conflict.targetType }}</dd>
          </div>
          <div>
            <dt>target_key</dt>
            <dd>{{ conflict.targetKey }}</dd>
          </div>
          <div>
            <dt>attempted</dt>
            <dd>
              <code>{{ conflict.attempted }}</code>
            </dd>
          </div>
          <div>
            <dt>current_release_id</dt>
            <dd>
              <code>{{ conflict.currentReleaseId || '（无）' }}</code>
            </dd>
          </div>
        </dl>
        <p class="muted">{{ conflict.suggestedAction }}</p>
        <button type="button" @click="reloadAfterConflict">重新加载后再试</button>
      </section>
    </section>

    <!-- publish success stays visible after the dialog closes -->
    <section v-if="publishResult" class="card result">
      <h3>发布成功</h3>
      <p>
        v{{ publishResult.release.version }} 已激活到
        {{
          targetLabel(publishResult.activation.target_type, publishResult.activation.target_key)
        }}。
      </p>
      <ul class="gate-chips">
        <li v-for="gate in publishGates" :key="gate.gate" :class="gate.status">
          {{ gate.gate }} {{ gate.name }}：{{ gate.status === 'pass' ? '通过' : '失败' }}
        </li>
      </ul>
      <ul v-if="publishWarnings.length" class="warnings">
        <li v-for="(warning, index) in publishWarnings" :key="index">
          {{ JSON.stringify(warning) }}
        </li>
      </ul>
    </section>

    <!-- rollback -->
    <section v-if="rollbackTarget" class="card">
      <h2>回滚 v{{ rollbackTarget.version }}</h2>
      <p class="muted">
        回滚只切换激活目标，不修改发布快照；目标需当前处于该版本，且存在更早的已发布版本。
      </p>
      <form class="form" @submit.prevent="submitRollback">
        <label>
          target_type
          <select v-model="rollbackForm.target_type">
            <option value="tenant">tenant</option>
            <option value="group">group</option>
            <option value="user">user</option>
          </select>
        </label>
        <label>
          target_key
          <input
            v-model.trim="rollbackForm.target_key"
            :placeholder="
              rollbackForm.target_type === 'tenant' ? '租户 id 或 code' : '角色 code / 用户 id'
            "
          />
        </label>
        <label class="wide">
          reason
          <input v-model.trim="rollbackForm.reason" maxlength="255" />
        </label>
        <div class="form-actions wide">
          <button type="submit" :disabled="rollingBack">
            {{ rollingBack ? '回滚中…' : '执行回滚' }}
          </button>
          <button type="button" class="secondary" @click="rollbackTarget = null">取消</button>
        </div>
      </form>
      <ApiErrorAlert :error="rollbackError" context="回滚" @retry="submitRollback" />
      <section v-if="rollbackResult" class="result">
        <h3>回滚结果</h3>
        <p class="muted">
          激活 {{ rollbackActivations.length }} 个，跳过 {{ rollbackSkipped.length }} 个。
        </p>
        <ul v-if="rollbackActivations.length" class="chips">
          <li v-for="item in rollbackActivations" :key="item.id">
            {{ targetLabel(item.target_type, item.target_key) }} → release
            <code>{{ item.release_id }}</code>
          </li>
        </ul>
        <ul v-if="rollbackSkipped.length" class="chips skipped">
          <li v-for="(item, index) in rollbackSkipped" :key="index">
            {{ targetLabel(item.target_type, item.target_key) }}：{{ item.reason }}
          </li>
        </ul>
      </section>
    </section>
  </section>
</template>

<style scoped>
.page {
  max-width: 1150px;
}
.page-head,
.panel-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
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
.card,
.active-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  padding: 0.9rem;
  margin: 1rem 0;
}
.active-grid,
.conflict-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
  gap: 0.5rem;
  margin: 0.5rem 0;
}
.active-grid div,
.conflict-grid div {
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
  word-break: break-all;
}
.active-query,
.filters {
  display: flex;
  gap: 0.8rem;
  flex-wrap: wrap;
  align-items: flex-end;
  margin: 0.5rem 0;
  font-size: 0.82rem;
}
.active-query label,
.filters label {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
}
.filters {
  margin-top: 1rem;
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
.versions {
  font-size: 0.76rem;
  color: var(--muted);
}
.badge {
  display: inline-block;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0 7px;
  font-size: 0.72rem;
}
.badge.published {
  border-color: #16a34a;
  color: #15803d;
}
.badge.draft {
  border-color: #d97706;
  color: #b45309;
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
.form {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 0.7rem;
  margin-top: 0.5rem;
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
.form-actions {
  display: flex;
  gap: 0.5rem;
}
.model-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 0.25rem;
  max-height: 220px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 0.4rem;
}
.check {
  flex-direction: row !important;
  align-items: center;
  gap: 0.4rem !important;
  font-size: 0.8rem;
}
.conflict {
  border: 1px solid #d97706;
  background: rgba(217, 119, 6, 0.08);
  border-radius: 8px;
  padding: 0.7rem 0.9rem;
  margin-top: 0.7rem;
}
.result {
  border: 1px solid #16a34a;
  border-radius: 8px;
  padding: 0.7rem 0.9rem;
  margin-top: 0.7rem;
}
.gate-chips,
.chips,
.warnings {
  list-style: none;
  padding: 0;
  margin: 0.4rem 0;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
  font-size: 0.8rem;
}
.gate-chips {
  flex-direction: row;
  flex-wrap: wrap;
}
.gate-chips li {
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0 8px;
}
.gate-chips li.pass {
  border-color: #16a34a;
  color: #15803d;
}
.gate-chips li.fail {
  border-color: #ef4444;
  color: #b91c1c;
}
.chips li {
  border-left: 2px solid #16a34a;
  padding-left: 0.4rem;
}
.chips.skipped li {
  border-left-color: #d97706;
}
.warnings li {
  border-left: 2px solid #d97706;
  padding-left: 0.4rem;
  word-break: break-all;
}
</style>
