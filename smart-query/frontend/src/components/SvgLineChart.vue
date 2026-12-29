<script setup lang="ts">
import { computed } from 'vue'

import type { ChartPoint } from '@/types/chart'

import {
  CHART_HEIGHT,
  CHART_WIDTH,
  MARGIN,
  formatTick,
  labelIndices,
  linePath,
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

function y(value: number): number {
  const { min, max } = scale.value
  return MARGIN.top + plotHeight - ((value - min) / (max - min || 1)) * plotHeight
}

const vertices = computed(() =>
  values.value.map((point, index) => ({
    ...point,
    x: centers.value[index] ?? 0,
    y: y(point.value),
  })),
)
const path = computed(() => linePath(vertices.value))
const visibleLabels = computed(() => labelIndices(values.value.length))
</script>

<template>
  <div class="chart">
    <p v-if="vertices.length === 0" class="chart-empty">暂无数据</p>
    <svg
      v-else
      :viewBox="`0 0 ${CHART_WIDTH} ${CHART_HEIGHT}`"
      role="img"
      :aria-label="`折线图，${vertices.length} 个数据点`"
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
        :y1="y(0)"
        :y2="y(0)"
        class="baseline"
      />
      <path v-if="vertices.length > 1" :d="path" class="line" />
      <line
        v-else-if="vertices.length === 1 && vertices[0]"
        :x1="vertices[0].x - 12"
        :x2="vertices[0].x + 12"
        :y1="vertices[0].y"
        :y2="vertices[0].y"
        class="line-single"
      />
      <g class="points">
        <circle
          v-for="(point, index) in vertices"
          :key="`point-${index}`"
          :cx="point.x"
          :cy="point.y"
          r="4"
          class="point"
        >
          <title>{{ point.label }}: {{ point.value }}{{ unit }}</title>
        </circle>
      </g>
      <g class="x-axis">
        <template v-for="index in visibleLabels" :key="`x-${index}`">
          <text
            v-if="vertices[index]"
            :x="centers[index]"
            :y="CHART_HEIGHT - MARGIN.bottom + 18"
            text-anchor="middle"
            class="tick-label"
          >
            <title>{{ vertices[index]?.label }}</title>
            {{ truncateLabel(vertices[index]?.label ?? '') }}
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
.line,
.line-single {
  fill: none;
  stroke: var(--primary);
  stroke-width: 2;
}
.point {
  fill: var(--primary);
  stroke: var(--surface);
  stroke-width: 1;
}
</style>
