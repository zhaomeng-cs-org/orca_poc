<script setup lang="ts">
import type { ValidationIssue } from '@/api/admin'
import { locateIssue } from '@/utils/adminErrors'

defineProps<{
  issues: ValidationIssue[]
  title?: string
}>()

function locationLabel(path: string): string {
  const location = locateIssue(path)
  if (location.kind === 'row') {
    return `${location.source} · 第 ${(location.row ?? 0) + 1} 行${
      location.field ? ` · 字段 ${location.field}` : ''
    }`
  }
  if (location.kind === 'resource') {
    return `${location.source} · ${location.field}`
  }
  return path
}
</script>

<template>
  <section v-if="issues.length" class="issues">
    <h4>{{ title || '问题列表' }}（{{ issues.length }}）</h4>
    <ul>
      <li
        v-for="(issue, index) in issues"
        :key="`${issue.path}-${issue.code}-${index}`"
        :class="issue.severity === 'warning' ? 'warning' : 'error'"
      >
        <span class="severity">{{ issue.severity === 'warning' ? '警告' : '错误' }}</span>
        <code class="path">{{ issue.path }}</code>
        <span class="where">{{ locationLabel(issue.path) }}</span>
        <span class="message">{{ issue.message }}</span>
        <span class="code-name">{{ issue.code }}</span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.issues {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 0.6rem 0.8rem;
  margin: 0.6rem 0;
  background: var(--surface);
}
h4 {
  margin: 0 0 0.4rem;
  font-size: 0.88rem;
}
ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}
li {
  display: grid;
  grid-template-columns: 3.2rem 1fr;
  gap: 0.15rem 0.5rem;
  padding: 0.35rem 0.5rem;
  border-left: 3px solid #ef4444;
  background: rgba(239, 68, 68, 0.05);
  border-radius: 4px;
  font-size: 0.82rem;
}
li.warning {
  border-left-color: #d97706;
  background: rgba(217, 119, 6, 0.07);
}
.severity {
  color: #b91c1c;
  font-weight: 600;
}
li.warning .severity {
  color: #b45309;
}
.path {
  font-size: 0.78rem;
}
.where {
  color: var(--muted);
  font-size: 0.78rem;
}
.message {
  grid-column: 2;
}
.code-name {
  grid-column: 2;
  color: var(--muted);
  font-size: 0.72rem;
}
</style>
