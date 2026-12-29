<script setup lang="ts">
import { computed } from 'vue'

import type { GraphResponse } from '@/api/admin'

const props = defineProps<{ graph: GraphResponse }>()

const ROW_HEIGHT = 46
const BOX_HEIGHT = 34
const LEFT_X = 10
const RIGHT_X = 430
const BOX_WIDTH = 240
const WIDTH = 690

interface Node {
  id: string
  label: string
  sub: string
  x: number
  y: number
}

const tableNodes = computed<Node[]>(() =>
  props.graph.tables.map((table, index) => ({
    id: table.id,
    label: table.business_name || table.table_name,
    sub: table.table_name,
    x: LEFT_X,
    y: 26 + index * ROW_HEIGHT,
  })),
)

const metricNodes = computed<Node[]>(() =>
  props.graph.metrics.map((metric, index) => ({
    id: metric.metric_id,
    label: metric.code,
    sub: `${metric.tables.length} 张表`,
    x: RIGHT_X,
    y: 26 + index * ROW_HEIGHT,
  })),
)

const height = computed(
  () => 26 + Math.max(tableNodes.value.length, metricNodes.value.length, 1) * ROW_HEIGHT,
)

const tableById = computed(() => new Map(tableNodes.value.map((node) => [node.id, node])))

interface Edge {
  key: string
  path: string
  metricId: string
  tableId: string
}

const edges = computed<Edge[]>(() => {
  const out: Edge[] = []
  for (const metric of props.graph.metrics) {
    const target = metricNodes.value.find((node) => node.id === metric.metric_id)
    if (!target) continue
    for (const ref of metric.tables) {
      const source = tableById.value.get(ref.table_id)
      if (!source) continue
      const x1 = source.x + BOX_WIDTH
      const y1 = source.y + BOX_HEIGHT / 2
      const x2 = target.x
      const y2 = target.y + BOX_HEIGHT / 2
      const mid = (x1 + x2) / 2
      out.push({
        key: `${metric.metric_id}-${ref.table_id}`,
        metricId: metric.metric_id,
        tableId: ref.table_id,
        path: `M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}`,
      })
    }
  }
  return out
})

function boxY(node: Node): number {
  return node.y
}

const lineage = computed(() => props.graph.lineage)
</script>

<template>
  <section class="graph">
    <h3>关系图</h3>
    <p v-if="!graph.tables.length && !graph.metrics.length" class="muted">
      该模型暂无表或指标，关系图为空。
    </p>
    <template v-else>
      <div class="canvas">
        <svg :viewBox="`0 0 ${WIDTH} ${height}`" role="img" aria-label="模型关系图">
          <text :x="LEFT_X" y="14" class="column-label">表</text>
          <text :x="RIGHT_X" y="14" class="column-label">指标</text>
          <path v-for="edge in edges" :key="edge.key" :d="edge.path" class="edge" fill="none" />
          <g v-for="node in tableNodes" :key="node.id">
            <rect
              :x="node.x"
              :y="boxY(node)"
              :width="BOX_WIDTH"
              :height="BOX_HEIGHT"
              rx="6"
              class="node table"
            />
            <text :x="node.x + 10" :y="boxY(node) + 15" class="node-label">
              {{ node.label }}
            </text>
            <text :x="node.x + 10" :y="boxY(node) + 29" class="node-sub">
              {{ node.sub }}
            </text>
          </g>
          <g v-for="node in metricNodes" :key="node.id">
            <rect
              :x="node.x"
              :y="boxY(node)"
              :width="BOX_WIDTH"
              :height="BOX_HEIGHT"
              rx="6"
              class="node metric"
            />
            <text :x="node.x + 10" :y="boxY(node) + 15" class="node-label">
              {{ node.label }}
            </text>
            <text :x="node.x + 10" :y="boxY(node) + 29" class="node-sub">
              {{ node.sub }}
            </text>
          </g>
        </svg>
      </div>

      <h4>依赖列表</h4>
      <ul class="relations">
        <li v-for="metric in graph.metrics" :key="metric.metric_id">
          <code>{{ metric.code }}</code>
          <span class="muted">依赖表</span>
          <span v-if="!metric.tables.length" class="muted">（无）</span>
          <span v-for="ref in metric.tables" :key="ref.table_id" class="chip">
            {{ ref.table_name }}
          </span>
          <span v-if="metric.expression_refs.length" class="muted">
            表达式引用：{{ metric.expression_refs.join(', ') }}
          </span>
        </li>
      </ul>

      <template v-if="lineage.length">
        <h4>Lineage（原始条目）</h4>
        <ul class="lineage">
          <li v-for="(item, index) in lineage" :key="index">
            <code>{{ JSON.stringify(item) }}</code>
          </li>
        </ul>
      </template>
    </template>
  </section>
</template>

<style scoped>
.graph {
  margin: 0.8rem 0;
}
.canvas {
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface);
  padding: 0.4rem;
}
svg {
  min-width: 620px;
  width: 100%;
  height: auto;
}
.column-label {
  fill: var(--muted);
  font-size: 11px;
}
.edge {
  stroke: var(--primary);
  stroke-width: 1.2;
  opacity: 0.6;
}
.node.table {
  fill: rgba(37, 99, 235, 0.1);
  stroke: var(--primary);
}
.node.metric {
  fill: rgba(22, 163, 74, 0.1);
  stroke: #16a34a;
}
.node-label {
  fill: var(--text);
  font-size: 12px;
}
.node-sub {
  fill: var(--muted);
  font-size: 10px;
}
.muted {
  color: var(--muted);
}
.relations,
.lineage {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}
.relations li {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  align-items: center;
  font-size: 0.82rem;
}
.chip {
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 0 8px;
  font-size: 0.76rem;
}
.lineage li code {
  font-size: 0.72rem;
  word-break: break-all;
}
h4 {
  margin: 0.6rem 0 0.3rem;
  font-size: 0.86rem;
}
</style>
