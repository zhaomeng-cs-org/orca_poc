<script setup lang="ts">
import { computed } from 'vue'

import type { ChartPoint } from '@/types/chart'

import { truncateLabel } from './chartScale'

const props = defineProps<{ points: ChartPoint[] }>()

const SIZE = 240
const CENTER = SIZE / 2
const RADIUS = 96
const PALETTE = [
  '#2563eb',
  '#16a34a',
  '#d97706',
  '#dc2626',
  '#7c3aed',
  '#0891b2',
  '#c026d3',
  '#65a30d',
]

interface Slice {
  label: string
  value: number
  path: string
  color: string
  percent: number
}

/** Pie only makes sense for non-negative values; ignore the rest. */
const usable = computed(() =>
  props.points
    .map((point) => ({
      label: point.label,
      value: typeof point.value === 'number' ? point.value : Number(point.value),
    }))
    .filter((point) => Number.isFinite(point.value) && point.value > 0),
)

const total = computed(() => usable.value.reduce((sum, point) => sum + point.value, 0))

function polar(angle: number): { x: number; y: number } {
  return {
    x: CENTER + RADIUS * Math.cos(angle),
    y: CENTER + RADIUS * Math.sin(angle),
  }
}

const slices = computed<Slice[]>(() => {
  if (usable.value.length < 2 || total.value <= 0) return []
  let angle = -Math.PI / 2
  return usable.value.map((point, index) => {
    const sweep = (point.value / total.value) * Math.PI * 2
    const start = polar(angle)
    const end = polar(angle + sweep)
    const largeArc = sweep > Math.PI ? 1 : 0
    angle += sweep
    return {
      label: point.label,
      value: point.value,
      color: PALETTE[index % PALETTE.length] ?? PALETTE[0]!,
      percent: (point.value / total.value) * 100,
      path: `M${CENTER},${CENTER} L${start.x},${start.y} A${RADIUS},${RADIUS} 0 ${largeArc} 1 ${end.x},${end.y} Z`,
    }
  })
})

const single = computed(() => (usable.value.length === 1 ? usable.value[0] : undefined))
</script>

<template>
  <div class="chart">
    <p v-if="usable.length === 0" class="chart-empty">暂无数据</p>
    <div v-else class="pie-layout">
      <svg
        :viewBox="`0 0 ${SIZE} ${SIZE}`"
        role="img"
        :aria-label="`饼图，${usable.length} 个分类`"
      >
        <template v-if="single">
          <circle :cx="CENTER" :cy="CENTER" :r="RADIUS" :fill="PALETTE[0]" class="slice">
            <title>{{ single.label }}: {{ single.value }} (100%)</title>
          </circle>
        </template>
        <template v-else>
          <path
            v-for="(slice, index) in slices"
            :key="`slice-${index}`"
            :d="slice.path"
            :fill="slice.color"
            class="slice"
          >
            <title>{{ slice.label }}: {{ slice.value }} ({{ slice.percent.toFixed(1) }}%)</title>
          </path>
        </template>
      </svg>
      <ul class="legend">
        <li v-for="(point, index) in usable" :key="`legend-${index}`">
          <span class="swatch" :style="{ background: PALETTE[index % PALETTE.length] }" />
          <span class="legend-label" :title="point.label">{{ truncateLabel(point.label) }}</span>
          <span class="legend-value">{{ point.value }}</span>
        </li>
      </ul>
    </div>
  </div>
</template>

<style scoped>
.chart-empty {
  color: var(--muted);
  padding: 1.5rem;
  text-align: center;
}
.pie-layout {
  display: flex;
  gap: 1rem;
  align-items: center;
  flex-wrap: wrap;
}
svg {
  width: 240px;
  max-width: 100%;
  height: auto;
}
.slice {
  stroke: var(--surface);
  stroke-width: 1;
}
.legend {
  list-style: none;
  padding: 0;
  margin: 0;
  font-size: 0.85rem;
}
.legend li {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  margin-bottom: 0.25rem;
}
.swatch {
  width: 10px;
  height: 10px;
  border-radius: 2px;
  flex: none;
}
.legend-label {
  color: var(--text);
}
.legend-value {
  color: var(--muted);
}
</style>
