<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  listAgents,
  listPrompts,
  publishAgent,
  publishPrompt,
  type AgentConfigRead,
  type PromptTemplateRead,
} from '@/api/admin'
import ApiErrorAlert from '@/components/ApiErrorAlert.vue'
import { AGENT_PUBLISH } from '@/constants/permissions'
import { useAuthStore } from '@/stores/auth'
import { usePermissionStore } from '@/stores/permission'
import { toUiError, type UiError } from '@/utils/adminErrors'

const auth = useAuthStore()
const permission = usePermissionStore()

const canPublish = () => permission.has(AGENT_PUBLISH)

const agents = ref<AgentConfigRead[]>([])
const prompts = ref<PromptTemplateRead[]>([])
const loading = ref(false)
const error = ref<UiError | null>(null)
const notice = ref('')
const actionError = ref<UiError | null>(null)
const publishing = ref<string | null>(null)

async function load(): Promise<void> {
  if (!auth.token) return
  loading.value = true
  error.value = null
  try {
    const [agentPage, promptPage] = await Promise.all([
      listAgents(auth.token, { limit: 200 }),
      listPrompts(auth.token, { limit: 200 }),
    ])
    agents.value = agentPage.items
    prompts.value = promptPage.items
  } catch (cause) {
    error.value = toUiError(cause)
  } finally {
    loading.value = false
  }
}

async function activateAgent(agent: AgentConfigRead): Promise<void> {
  if (!auth.token || !canPublish()) return
  publishing.value = agent.id
  actionError.value = null
  notice.value = ''
  try {
    const updated = await publishAgent(auth.token, agent.id)
    notice.value = `Agent「${updated.name}」v${updated.version} 已激活。`
    await load()
  } catch (cause) {
    actionError.value = toUiError(cause)
  } finally {
    publishing.value = null
  }
}

async function activatePrompt(prompt: PromptTemplateRead): Promise<void> {
  if (!auth.token || !canPublish()) return
  publishing.value = prompt.id
  actionError.value = null
  notice.value = ''
  try {
    const updated = await publishPrompt(auth.token, prompt.id)
    notice.value = `提示词「${updated.code}」v${updated.version} 已激活。`
    await load()
  } catch (cause) {
    actionError.value = toUiError(cause)
  } finally {
    publishing.value = null
  }
}

function statusTone(status: string): string {
  if (status === 'active') return 'active'
  if (status === 'draft') return 'draft'
  return 'archived'
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="page">
    <div class="page-head">
      <h1>Agent / 提示词版本</h1>
      <span class="muted">只读列表 · 激活需 agent:publish</span>
    </div>
    <p class="muted">
      每行是一个版本；publish 把该版本置为 active
      并归档同组旧版本。已发布版本不可变，门禁/冲突错误沿用统一错误信封展示。
    </p>

    <p v-if="notice" class="notice">{{ notice }}</p>
    <ApiErrorAlert :error="error" context="加载版本列表" @retry="load" />
    <ApiErrorAlert :error="actionError" context="激活版本" />

    <section class="card">
      <h2>Agent 配置</h2>
      <p v-if="loading && !agents.length" class="muted">加载中…</p>
      <p v-else-if="!agents.length" class="empty">还没有 Agent 配置。</p>
      <table v-else class="grid">
        <thead>
          <tr>
            <th>名称</th>
            <th>版本</th>
            <th>状态</th>
            <th>模型</th>
            <th>更新时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="agent in agents" :key="agent.id">
            <td>{{ agent.name }}</td>
            <td>v{{ agent.version }}</td>
            <td>
              <span class="badge" :class="statusTone(agent.status)">{{ agent.status }}</span>
            </td>
            <td>
              <code>{{ agent.llm_model }}</code>
            </td>
            <td class="muted">{{ new Date(agent.updated_at).toLocaleString() }}</td>
            <td>
              <button
                v-if="canPublish() && agent.status === 'draft'"
                type="button"
                :disabled="publishing === agent.id"
                @click="activateAgent(agent)"
              >
                {{ publishing === agent.id ? '激活中…' : '发布并激活' }}
              </button>
              <span v-else class="muted">{{
                agent.status === 'active' ? '当前生效' : '不可变'
              }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="card">
      <h2>提示词模板</h2>
      <p v-if="loading && !prompts.length" class="muted">加载中…</p>
      <p v-else-if="!prompts.length" class="empty">还没有提示词模板。</p>
      <table v-else class="grid">
        <thead>
          <tr>
            <th>code</th>
            <th>名称</th>
            <th>类型</th>
            <th>版本</th>
            <th>状态</th>
            <th>更新时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="prompt in prompts" :key="prompt.id">
            <td>
              <code>{{ prompt.code }}</code>
            </td>
            <td>{{ prompt.name }}</td>
            <td>{{ prompt.template_type }}</td>
            <td>v{{ prompt.version }}</td>
            <td>
              <span class="badge" :class="statusTone(prompt.status)">{{ prompt.status }}</span>
            </td>
            <td class="muted">{{ new Date(prompt.updated_at).toLocaleString() }}</td>
            <td>
              <button
                v-if="canPublish() && prompt.status === 'draft'"
                type="button"
                :disabled="publishing === prompt.id"
                @click="activatePrompt(prompt)"
              >
                {{ publishing === prompt.id ? '激活中…' : '发布并激活' }}
              </button>
              <span v-else class="muted">{{
                prompt.status === 'active' ? '当前生效' : '不可变'
              }}</span>
            </td>
          </tr>
        </tbody>
      </table>
    </section>
  </section>
</template>

<style scoped>
.page {
  max-width: 1150px;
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
.empty {
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 1rem;
  color: var(--muted);
  text-align: center;
}
.notice {
  border: 1px solid var(--primary);
  border-radius: 8px;
  padding: 0.5rem 0.75rem;
  font-size: 0.85rem;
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
}
</style>
