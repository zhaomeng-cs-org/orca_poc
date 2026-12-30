/** Small helpers shared by the hand-drawn SVG charts (no chart library). */

import type { ChartPoint } from '@/types/chart'

export const CHART_WIDTH = 640
export const CHART_HEIGHT = 260
export const MARGIN = { top: 16, right: 16, bottom: 52, left: 64 }

export interface NumericPoint {
  label: string
  value: number
}

/** Keep only finite numbers; strings may carry Decimal values from the API. */
export function numericPoints(points: ChartPoint[]): NumericPoint[] {
  const out: NumericPoint[] = []
  for (const point of points) {
    const raw = typeof point.value === 'number' ? point.value : Number(point.value)
    if (Number.isFinite(raw)) out.push({ label: point.label, value: raw })
  }
  return out
}

export interface Scale {
  min: number
  max: number
  ticks: number[]
}

/**
 * A zero-inclusive, "nice" linear domain. Values such as [1, 1e6] produce
 * non-overlapping ticks; a single value still gets a non-degenerate domain.
 */
export function niceScale(values: number[], tickCount = 5): Scale {
  const finite = values.filter((value) => Number.isFinite(value))
  let min = finite.length ? Math.min(0, ...finite) : 0
  let max = finite.length ? Math.max(0, ...finite) : 1
  if (min === max) {
    // All values are 0 (or there are none): use a unit domain.
    if (max === 0) max = 1
    else min = max > 0 ? 0 : min
  }
  const span = max - min
  const rough = span / Math.max(1, tickCount - 1)
  const magnitude = 10 ** Math.floor(Math.log10(rough))
  const residual = rough / magnitude
  const step = (residual <= 1 ? 1 : residual <= 2 ? 2 : residual <= 5 ? 5 : 10) * magnitude
  const start = Math.floor(min / step) * step
  const end = Math.ceil(max / step) * step
  const ticks: number[] = []
  for (let value = start; value <= end + step / 2; value += step) {
    // Avoid -0 artefacts from floating point accumulation.
    ticks.push(Math.abs(value) < step / 1e6 ? 0 : Number(value.toFixed(10)))
  }
  return { min: ticks[0] ?? min, max: ticks[ticks.length - 1] ?? max, ticks }
}

/** Compact tick text so 1e6-scale labels cannot overlap. */
export function formatTick(value: number): string {
  const abs = Math.abs(value)
  if (abs >= 1e9) return `${trim(value / 1e9)}B`
  if (abs >= 1e6) return `${trim(value / 1e6)}M`
  if (abs >= 1e3) return `${trim(value / 1e3)}k`
  return trim(value)
}

function trim(value: number): string {
  if (Number.isInteger(value)) return String(value)
  return value.toFixed(2).replace(/\.?0+$/, '')
}

export function truncateLabel(label: string, max = 14): string {
  if (label.length <= max) return label
  return `${label.slice(0, max - 1)}…`
}

/** Evenly spaced x centres; a single point sits in the middle. */
export function xCenters(count: number, left: number, width: number): number[] {
  if (count <= 0) return []
  if (count === 1) return [left + width / 2]
  const gap = width / count
  return Array.from({ length: count }, (_, index) => left + gap * (index + 0.5))
}

/** Show at most maxLabels x labels without overlapping. */
export function labelIndices(count: number, maxLabels = 8): number[] {
  if (count <= maxLabels) return Array.from({ length: count }, (_, index) => index)
  const stride = Math.ceil(count / maxLabels)
  return Array.from({ length: Math.ceil(count / stride) }, (_, index) => index * stride)
}

export function linePath(points: { x: number; y: number }[]): string {
  return points.map((point, index) => `${index === 0 ? 'M' : 'L'}${point.x},${point.y}`).join(' ')
}
