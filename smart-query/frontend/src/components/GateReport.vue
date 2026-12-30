<script setup lang="ts">
import { computed } from 'vue'

import { gateReport, type GateViolation } from '@/utils/adminErrors'

const props = defineProps<{
  details: Record<string, unknown>
}>()

const report = computed(() => gateReport(props.details))

const byGate = computed(() => {
  const groups = new Map<string, GateViolation[]>()
  for (const gate of report.value.gates) groups.set(gate, [])
  for (const violation of report.value.violations) {
    const bucket = groups.get(violation.rule)
    if (bucket) bucket.push(violation)
    else groups.set(violation.rule, [violation])
  }
  return [...groups.entries()].map(([gate, items]) => ({
    gate,
    items,
    summary: report.value.summaries.find((item) => item.gate === gate) ?? null,
  }))
})

const summaryOf = computed(() => {
  const map = new Map(report.value.summaries.map((item) => [item.gate, item]))
  return report.value.gates.map((gate) => ({
    gate,
    summary: map.get(gate) ?? null,
  }))
})
</script>

<template>
  <section class="gate-report" role="alert">
    <h3>发布门禁未通过（SMQ-REL-003）</h3>
    <p class="muted">
      下列五类门禁的结果一次性全部展示；修复全部错误后重新发布。共
      {{ report.violations.length }} 条错误、{{ report.warnings.length }} 条警告。
    </p>

    <ul class="summary">
      <li v-for="item in summaryOf" :key="item.gate" :class="item.summary?.status ?? 'unknown'">
        <span class="gate">{{ item.gate }}</span>
        <span class="name">{{ item.summary?.name ?? '' }}</span>
        <span class="status">
          {{ item.summary ? (item.summary.status === 'pass' ? '通过' : '未通过') : '未返回' }}
        </span>
        <span class="counts">
          {{ item.summary?.errorCount ?? 0 }} 错误 / {{ item.summary?.warningCount ?? 0 }} 警告
        </span>
      </li>
    </ul>

    <div v-for="group in byGate" :key="group.gate" class="gate-group">
      <h4>
        {{ group.gate }}
        <span class="muted">{{ group.items[0]?.ruleLabel ?? '' }}</span>
        <span class="badge" :class="group.items.length ? 'fail' : 'pass'">
          {{ group.items.length ? `${group.items.length} 条` : '无违规' }}
        </span>
      </h4>
      <ul v-if="group.items.length" class="violations">
        <li v-for="(violation, index) in group.items" :key="`${group.gate}-${index}`">
          <span class="resource">{{ violation.resourceType }}</span>
          <code class="identifier">{{ violation.identifier }}</code>
          <span class="message">{{ violation.message }}</span>
          <span class="rule">{{ violation.rule }}</span>
        </li>
      </ul>
    </div>

    <div v-if="report.warnings.length" class="warnings">
      <h4>警告（不阻断发布）</h4>
      <ul>
        <li v-for="(warning, index) in report.warnings" :key="`warn-${index}`">
          <span class="rule">{{ warning.rule }}</span>
          <span class="resource">{{ warning.resourceType }}</span>
          <code>{{ warning.identifier }}</code>
          <span>{{ warning.message }}</span>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.gate-report {
  border: 1px solid #ef4444;
  background: rgba(239, 68, 68, 0.06);
  border-radius: 8px;
  padding: 0.8rem 0.9rem;
  margin: 0.6rem 0;
}
h3 {
  margin: 0 0 0.3rem;
  font-size: 1rem;
}
h4 {
  margin: 0.5rem 0 0.3rem;
  font-size: 0.86rem;
}
.muted {
  color: var(--muted);
}
.summary {
  list-style: none;
  margin: 0.5rem 0;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 0.4rem;
}
.summary li {
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 0.35rem 0.5rem;
  font-size: 0.78rem;
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  background: var(--surface);
}
.summary li.fail {
  border-color: #ef4444;
}
.summary li.pass {
  border-color: #16a34a;
}
.gate {
  font-family: 'Cascadia Code', 'Consolas', monospace;
}
.status {
  margin-left: auto;
  font-weight: 600;
}
.counts {
  width: 100%;
  color: var(--muted);
}
.badge {
  border-radius: 999px;
  padding: 0 6px;
  font-size: 0.7rem;
  border: 1px solid var(--border);
}
.badge.fail {
  border-color: #ef4444;
  color: #b91c1c;
}
.badge.pass {
  border-color: #16a34a;
  color: #15803d;
}
.violations,
.warnings ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
}
.violations li,
.warnings li {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  font-size: 0.8rem;
  padding: 0.25rem 0.4rem;
  border-left: 2px solid #ef4444;
  background: var(--surface);
  border-radius: 4px;
}
.warnings {
  margin-top: 0.6rem;
}
.warnings li {
  border-left-color: #d97706;
}
.resource {
  color: var(--muted);
}
.identifier {
  font-size: 0.76rem;
}
.rule {
  margin-left: auto;
  color: var(--muted);
  font-family: 'Cascadia Code', 'Consolas', monospace;
  font-size: 0.72rem;
}
</style>
