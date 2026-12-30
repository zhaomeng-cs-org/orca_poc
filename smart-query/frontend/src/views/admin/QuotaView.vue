<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import {
  effectiveQuota,
  listQuotaPolicies,
  type EffectiveQuotaRead,
  type QuotaPolicyRead,
} from '@/api/admin'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import { useAuthStore } from '@/stores/auth'
import { toUiError, type UiError } from '@/utils/adminErrors'

const auth = useAuthStore()

const policies = ref<QuotaPolicyRead[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref<UiError | null>(null)
const subjectFilter = ref('')

const lookup = reactive({ user_id: '', role_keys: '', period: 'month' as 'day' | 'month' })
const effective = ref<EffectiveQuotaRead | null>(null)
const effectiveError = ref<UiError | null>(null)
const effectiveLoading = ref(false)

const CAPS = [
  ['max_queries', '查询次数'],
  ['max_rows', '返回行数'],
  ['max_runtime_ms', '运行时长(ms)'],
  ['max_llm_tokens', 'LLM tokens'],
] as const

async function load(): Promise<void> {
  if (!auth.token) return
  loading.value = true
  error.value = null
  try {
    const result = await listQuotaPolicies(auth.token, {
      limit: 200,
      subject_type: subjectFilter.value || undefined,
    })
    policies.value = result.items
    total.value = result.total
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

async function resolveEffective(): Promise<void> {
  if (!auth.token) return
  effectiveLoading.value = true
  effectiveError.value = null
  effective.value = null
  try {
    effective.value = await effectiveQuota(auth.token, {
      user_id: lookup.user_id || undefined,
      role_keys: lookup.role_keys
        .split(',')
        .map((key) => key.trim())
        .filter(Boolean),
      period: lookup.period,
    })
  } catch (cause) {
    effectiveError.value = toUiError(cause)
  } finally {
    effectiveLoading.value = false
  }
}

function cap(value: number | null): string {
  return value == null ? '不限' : String(value)
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="page">
    <div class="page-head">
      <h1>配额策略</h1>
      <span class="muted">只读 · quota:read</span>
    </div>
    <p class="muted">
      生效值按 user 覆盖 &gt; role 覆盖 &gt; tenant 默认解析；下表展示每个上限由哪个主体决定。
    </p>

    <!-- effective values -->
    <section class="card">
      <h2>生效值查询</h2>
      <form class="filters" @submit.prevent="resolveEffective">
        <label>
          用户 ID
          <input v-model.trim="lookup.user_id" placeholder="可选" />
        </label>
        <label>
          角色 code（逗号分隔）
          <input v-model.trim="lookup.role_keys" placeholder="analyst,auditor" />
        </label>
        <label>
          周期
          <select v-model="lookup.period">
            <option value="month">month</option>
            <option value="day">day</option>
          </select>
        </label>
        <div class="filter-actions">
          <button type="submit" :disabled="effectiveLoading">
            {{ effectiveLoading ? '解析中…' : '解析' }}
          </button>
        </div>
      </form>
      <ApiErrorAlert :error="effectiveError" context="解析生效配额" @retry="resolveEffective" />
      <table v-if="effective" class="grid">
        <thead>
          <tr>
            <th>上限</th>
            <th>生效值</th>
            <th>来源</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="[key, label] in CAPS" :key="key">
            <td>
              {{ label }} <code>{{ key }}</code>
            </td>
            <td>{{ cap(effective.effective[key]) }}</td>
            <td>
              <code>{{ effective.source[key] }}</code>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="effective" class="muted">
        周期 {{ effective.period }}；用户 {{ effective.user_id || '—' }}；角色
        {{ effective.role_keys.length ? effective.role_keys.join(', ') : '—' }}
      </p>
    </section>

    <!-- policy list -->
    <div class="filters">
      <label>
        主体类型
        <select v-model="subjectFilter" @change="load">
          <option value="">全部</option>
          <option value="tenant">tenant</option>
          <option value="user">user</option>
          <option value="role">role</option>
        </select>
      </label>
      <span class="muted">共 {{ total }} 条</span>
    </div>

    <ApiErrorAlert :error="error" context="加载配额策略" @retry="load" />
    <p v-if="loading && !policies.length" class="muted">加载中…</p>
    <p v-else-if="!policies.length && !error" class="empty">还没有配额策略。</p>

    <table v-else class="grid">
      <thead>
        <tr>
          <th>主体</th>
          <th>周期</th>
          <th>查询次数</th>
          <th>返回行数</th>
          <th>运行时长</th>
          <th>LLM tokens</th>
          <th>启用</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="policy in policies" :key="policy.id">
          <td>
            <span class="badge">{{ policy.subject_type }}</span>
            <code>{{ policy.subject_key }}</code>
          </td>
          <td>{{ policy.period }}</td>
          <td>{{ cap(policy.max_queries) }}</td>
          <td>{{ cap(policy.max_rows) }}</td>
          <td>{{ cap(policy.max_runtime_ms) }}</td>
          <td>{{ cap(policy.max_llm_tokens) }}</td>
          <td>{{ policy.is_active ? '是' : '否' }}</td>
        </tr>
      </tbody>
    </table>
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
.card {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  padding: 0.9rem;
  margin: 1rem 0;
}
.filters {
  display: flex;
  gap: 0.8rem;
  flex-wrap: wrap;
  align-items: flex-end;
  margin: 0.5rem 0 1rem;
  font-size: 0.82rem;
}
.filters label {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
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
.badge {
  display: inline-block;
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0 7px;
  margin-right: 0.4rem;
  font-size: 0.72rem;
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
