<script setup lang="ts">
import type { AppliedPolicy } from '@/types/sse'

defineProps<{
  title: string
  sql: string
  dialect?: string | null
  policies?: AppliedPolicy[]
  warnings?: string[]
}>()

function describe(detail: Record<string, unknown>): string {
  const entries = Object.entries(detail)
  if (entries.length === 0) return ''
  return entries.map(([key, value]) => `${key}=${JSON.stringify(value)}`).join(', ')
}
</script>

<template>
  <section class="sql-block">
    <h3>
      {{ title }} <span v-if="dialect" class="dialect">{{ dialect }}</span>
    </h3>
    <pre class="sql"><code>{{ sql }}</code></pre>
    <div v-if="policies && policies.length" class="policies">
      <strong>已应用策略</strong>
      <ul>
        <li v-for="(policy, index) in policies" :key="`policy-${index}`">
          <span class="policy-type">{{ policy.type }}</span>
          <span class="policy-detail">{{ describe(policy.detail) }}</span>
        </li>
      </ul>
    </div>
    <ul v-if="warnings && warnings.length" class="warnings">
      <li v-for="(warning, index) in warnings" :key="`warning-${index}`">{{ warning }}</li>
    </ul>
  </section>
</template>

<style scoped>
.sql-block h3 {
  font-size: 0.95rem;
  margin: 0 0 0.4rem;
}
.dialect {
  color: var(--muted);
  font-weight: 400;
  font-size: 0.75rem;
}
.sql {
  margin: 0;
  padding: 0.7rem;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  overflow: auto;
  max-height: 240px;
}
code {
  font-family: 'Cascadia Code', 'Consolas', 'SFMono-Regular', monospace;
  font-size: 0.82rem;
  white-space: pre;
}
.policies {
  margin-top: 0.5rem;
  font-size: 0.82rem;
}
.policies ul,
.warnings {
  margin: 0.3rem 0 0;
  padding-left: 1.1rem;
}
.policy-type {
  font-weight: 600;
  margin-right: 0.4rem;
}
.policy-detail {
  color: var(--muted);
}
.warnings {
  color: #b45309;
  font-size: 0.8rem;
}
</style>
