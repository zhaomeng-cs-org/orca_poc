<script setup lang="ts">
import { computed } from 'vue'

import type { ChartPoint } from '@/types/chart'

import {
  CHART_HEIGHT,
  CHART_WIDTH,
  MARGIN,
  formatTick,
  labelIndices,
  niceScale,
  numericPoints,
  truncateLabel,
  xCenters,
} from './chartScale'

const props = withDefaults(defineProps<{ points: ChartPoint[]; unit?: string }>(), {
  unit: '',
})

const values = computed(() => numericPoints(props.points))
const scale = computed(() => niceScale(values.value.map((point) => point.value)))
const plotWidth = CHART_WIDTH - MARGIN.left - MARGIN.right
const plotHeight = CHART_HEIGHT - MARGIN.top - MARGIN.bottom
const centers = computed(() => xCenters(values.value.length, MARGIN.left, plotWidth))
const barWidth = computed(() => {
  if (values.value.length === 0) return 0
  return Math.max(8, Math.min(48, (plotWidth / values.value.length) * 0.6))
})

function y(value: number): number {
  const { min, max } = scale.value
  return MARGIN.top + plotHeight - ((value - min) / (max - min || 1)) * plotHeight
}

const zeroY = computed(() => y(0))
const bars = computed(() =>
  values.value.map((point, index) => {
    const top = Math.min(y(point.value), zeroY.value)
    const height = Math.max(1, Math.abs(y(point.value) - zeroY.value))
    const x = (centers.value[index] ?? 0) - barWidth.value / 2
    return { ...point, x, top, height }
  }),
)
const visibleLabels = computed(() => labelIndices(values.value.length))
</script>

<template>
  <div class="chart">
    <p v-if="bars.length === 0" class="chart-empty">暂无数据</p>
    <svg
      v-else
      :viewBox="`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`"
      role="img"
      :aria-label="`柱状图，${bars.length} 个数据点`"
    >
      <g class="y-axis">
        <template v-for="tick in scale.ticks" :key="`y-${tick}`">
          <line
            :x1="MARGIN.left"
            :x2="CHART_WIDTH - MARGIN.right"
            :y1="y(tick)"
            :y2="y(tick)"
            class="grid"
          />
          <text :x="MARGIN.left - 8" :y="y(tick) + 4" text-anchor="end" class="tick-label">
            {{ formatTick(tick) }}
          </text>
        </template>
      </g>
      <line
        :x1="MARGIN.left"
        :x2="CHART_WIDTH - MARGIN.right"
        :y1="zeroY"
        :y2="zeroY"
        class="baseline"
      />
      <g class="bars">
        <rect
          v-for="(bar, index) in bars"
          :key="`bar-${index}`"
          :x="bar.x"
          :y="bar.top"
          :width="barWidth"
          :height="bar.height"
          class="bar"
        >
          <title>{{ bar.label }}: {{ bar.value }}{{ unit }}</title>
        </rect>
      </g>
      <g class="x-axis">
        <template v-for="index in visibleLabels" :key="`x-${index}`">
          <text
            v-if="bars[index]"
            :x="centers[index]"
            :y="CHART_HEIGHT - MARGIN.bottom + 18"
            text-anchor="middle"
            class="tick-label"
          >
            <title>{{ bars[index]?.label }}</title>
            {{ truncateLabel(bars[index]?.label ?? '') }}
          </text>
        </template>
      </g>
    </svg>
  </div>
</template>

<style scoped>
.chart-empty {
  color: var(--muted);
  padding: 1.5rem;
  text-align: center;
}
svg {
  width: 100%;
  height: auto;
  display: block;
}
.grid {
  stroke: var(--border);
  stroke-dasharray: 3 3;
}
.baseline {
  stroke: var(--muted);
}
.tick-label {
  fill: var(--muted);
  font-size: 11px;
}
.bar {
  fill: var(--primary);
  opacity: 0.85;
}
</style>
