<script setup lang="ts">
import { computed } from 'vue'

import type { ClientError } from '@/composables/useTurnStream'
import type { StreamErrorEvent } from '@/types/sse'

const props = defineProps<{
  error?: ClientError | null
  streamError?: StreamErrorEvent | null
  protocolError?: string | null
}>()

const emit = defineEmits<{
  retry: []
  refreshAuth: []
}>()

interface FieldError {
  field: string
  message: string
  type: string
}

const code = computed(() => props.streamError?.code ?? props.error?.code ?? '')
const message = computed(() => {
  if (props.protocolError) return props.protocolError
  if (props.streamError) return props.streamError.message
  return props.error?.message ?? '请求失败'
})
const traceId = computed(() => props.error?.traceId ?? '')
const details = computed<Record<string, unknown>>(
  () => props.streamError?.details ?? props.error?.details ?? {},
)

const fieldErrors = computed<FieldError[]>(() => {
  const raw = details.value.field_errors
  if (!Array.isArray(raw)) return []
  return raw.filter(
    (item): item is FieldError =>
      typeof item === 'object' &&
      item !== null &&
      'field' in item &&
      'message' in item &&
      typeof (item as Record<string, unknown>).field === 'string' &&
      typeof (item as Record<string, unknown>).message === 'string',
  )
})

const permChanged = computed(
  () =>
    (code.value === 'SMQ-AUTH-006' && details.value.reason === 'perm_changed') ||
    props.error?.status === 401,
)
const retryable = computed(
  () =>
    props.error?.status === 429 ||
    props.error?.status === 503 ||
    props.streamError?.recoverable === true ||
    props.protocolError != null ||
    props.error?.status === 0,
)

// Turn creation returns the generic 422 code for an unavailable datasource;
// only details.reason tells the asking user what to do. Map it to Chinese here
// instead of showing the raw English backend message.
const datasourceReason = computed(() => {
  if (code.value !== 'SMQ-COMMON-422') return null
  const reason = details.value.reason
  return reason === 'datasource_unverified' || reason === 'datasource_probe_failed' ? reason : null
})
const headline = computed(() => {
  if (datasourceReason.value === 'datasource_unverified') {
    return '当前发布绑定的数据源尚未通过真实实例验证，暂时无法问数。请先在数据源页完成探测/验证，并确认发布已激活。'
  }
  if (datasourceReason.value === 'datasource_probe_failed') {
    return '当前发布绑定的数据源最近一次探测失败，暂时无法问数。请在数据源页重新探测，恢复后重试。'
  }
  return message.value
})
</script>

<template>
  <section class="error-panel" role="alert">
    <p class="headline">
      <span class="code">{{ code || 'PROTOCOL' }}</span>
      {{ headline }}
    </p>
    <ul v-if="fieldErrors.length" class="fields">
      <li v-for="fieldError in fieldErrors" :key="fieldError.field">
        <code>{{ fieldError.field }}</code>: {{ fieldError.message }}
        <span class="type">({{ fieldError.type }})</span>
      </li>
    </ul>
    <p v-if="traceId" class="trace">
      trace_id: <code>{{ traceId }}</code>
    </p>
    <p v-if="permChanged" class="hint">权限已变更。请刷新登录态后重试；若刷新失败将返回登录页。</p>
    <div class="actions">
      <button v-if="permChanged" type="button" @click="emit('refreshAuth')">刷新权限并重试</button>
      <button v-if="retryable" type="button" class="secondary" @click="emit('retry')">重试</button>
    </div>
  </section>
</template>

<style scoped>
.error-panel {
  border: 1px solid #ef4444;
  background: rgba(239, 68, 68, 0.08);
  border-radius: 8px;
  padding: 0.7rem 0.9rem;
  margin-top: 0.6rem;
}
.headline {
  margin: 0;
  font-weight: 600;
}
.code {
  font-family: 'Cascadia Code', 'Consolas', monospace;
  font-size: 0.78rem;
  margin-right: 0.4rem;
  color: #b91c1c;
}
.fields {
  margin: 0.4rem 0 0;
  padding-left: 1.1rem;
  font-size: 0.82rem;
}
.type {
  color: var(--muted);
}
.trace {
  margin: 0.4rem 0 0;
  font-size: 0.78rem;
  color: var(--muted);
}
.hint {
  margin: 0.4rem 0 0;
  font-size: 0.82rem;
}
.actions {
  display: flex;
  gap: 0.5rem;
  margin-top: 0.6rem;
}
button {
  padding: 0.35rem 0.8rem;
  border: none;
  border-radius: 6px;
  background: var(--primary);
  color: #fff;
  cursor: pointer;
  font: inherit;
}
button.secondary {
  background: var(--surface);
  color: var(--text);
  border: 1px solid var(--border);
}
</style>
