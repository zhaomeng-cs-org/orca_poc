<script setup lang="ts">
import { computed } from 'vue'

import { fieldErrorsOf, isRetryable, type UiError } from '@/utils/adminErrors'

const props = defineProps<{
  error: UiError | null
  /** Optional short action context, e.g. "加载数据源失败". */
  context?: string
}>()

const emit = defineEmits<{ retry: [] }>()

const fieldErrors = computed(() => (props.error ? fieldErrorsOf(props.error.details) : []))
const retryable = computed(() => isRetryable(props.error))
const detailsText = computed(() => {
  if (!props.error) return ''
  const rest = { ...props.error.details }
  delete rest.field_errors
  return Object.keys(rest).length ? JSON.stringify(rest) : ''
})
</script>

<template>
  <section v-if="error" class="error-panel" role="alert">
    <p class="headline">
      <span class="code">{{ error.code }}</span>
      <span v-if="context" class="context">{{ context }}：</span>{{ error.message }}
    </p>
    <ul v-if="fieldErrors.length" class="fields">
      <li v-for="fieldError in fieldErrors" :key="`${fieldError.field}-${fieldError.type}`">
        <code>{{ fieldError.field }}</code>: {{ fieldError.message }}
        <span class="muted">({{ fieldError.type }})</span>
      </li>
    </ul>
    <p v-if="detailsText && !fieldErrors.length" class="details">
      <code>{{ detailsText }}</code>
    </p>
    <p class="trace">
      trace_id: <code>{{ error.traceId || '（响应未提供）' }}</code>
    </p>
    <p v-if="retryable" class="hint">
      网络中断、超时、503 或 429 均可重试；若持续失败请把 trace_id 提供给管理员。
    </p>
    <button v-if="retryable" type="button" class="secondary" @click="emit('retry')">重试</button>
  </section>
</template>

<style scoped>
.error-panel {
  border: 1px solid #ef4444;
  background: rgba(239, 68, 68, 0.08);
  border-radius: 8px;
  padding: 0.7rem 0.9rem;
  margin: 0.6rem 0;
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
.context {
  color: var(--muted);
  font-weight: 400;
}
.fields {
  margin: 0.4rem 0 0;
  padding-left: 1.1rem;
  font-size: 0.82rem;
}
.details {
  margin: 0.4rem 0 0;
  font-size: 0.78rem;
  word-break: break-all;
}
.muted {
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
button {
  margin-top: 0.5rem;
  padding: 0.35rem 0.8rem;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--text);
  cursor: pointer;
  font: inherit;
}
</style>
