/**
 * Boundary states for the self-drawn SVG charts (no chart library):
 * empty data, a single point, extreme scales/negatives, long labels.
 */
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import SvgBarChart from '../SvgBarChart.vue'
import SvgLineChart from '../SvgLineChart.vue'
import SvgPieChart from '../SvgPieChart.vue'
import type { ChartPoint } from '@/types/chart'

const longLabel = '这是一个非常非常非常非常非常非常长的分类标签用于测试截断行为'
const extremes: ChartPoint[] = [
  { label: 'tiny', value: 1 },
  { label: 'huge', value: 1_000_000 },
  { label: 'negative', value: -250 },
]

describe('SvgBarChart', () => {
  it('renders an empty state without axes for zero rows', () => {
    const wrapper = mount(SvgBarChart, { props: { points: [] } })
    expect(wrapper.text()).toContain('暂无数据')
    expect(wrapper.find('svg').exists()).toBe(false)
  })

  it('gives a single bar a visible width', () => {
    const wrapper = mount(SvgBarChart, { props: { points: [{ label: 'only', value: 42 }] } })
    const bars = wrapper.findAll('rect.bar')
    expect(bars).toHaveLength(1)
    expect(Number(bars[0]?.attributes('width'))).toBeGreaterThan(0)
    expect(wrapper.find('svg').attributes('viewBox')).toBe('0 0 640 260')
  })

  it('keeps ticks unique and inside the plot for extreme and negative values', () => {
    const wrapper = mount(SvgBarChart, { props: { points: extremes } })
    expect(wrapper.findAll('rect.bar')).toHaveLength(3)
    const ticks = wrapper.findAll('.y-axis text').map((node) => node.text())
    expect(new Set(ticks).size).toBe(ticks.length)
    expect(ticks.length).toBeLessThanOrEqual(9)
    expect(ticks.some((text) => text.endsWith('M'))).toBe(true)
    for (const node of wrapper.findAll('.y-axis text')) {
      expect(Number(node.attributes('x'))).toBeGreaterThanOrEqual(0)
    }
  })

  it('truncates a long x label but keeps the full text in <title>', () => {
    const wrapper = mount(SvgBarChart, {
      props: { points: [{ label: longLabel, value: 1 }] },
    })
    const label = wrapper.find('.x-axis text')
    expect(label.find('title').text()).toBe(longLabel)
    expect(label.html()).toContain('…')
  })
})

describe('SvgLineChart', () => {
  it('renders an empty state without axes for zero rows', () => {
    const wrapper = mount(SvgLineChart, { props: { points: [] } })
    expect(wrapper.text()).toContain('暂无数据')
    expect(wrapper.find('svg').exists()).toBe(false)
  })

  it('keeps a single point visible', () => {
    const wrapper = mount(SvgLineChart, { props: { points: [{ label: 'only', value: 7 }] } })
    expect(wrapper.findAll('circle.point')).toHaveLength(1)
    expect(wrapper.find('.line-single').exists()).toBe(true)
    expect(wrapper.find('path.line').exists()).toBe(false)
  })

  it('draws all extreme points and unique, non-negative tick labels', () => {
    const wrapper = mount(SvgLineChart, { props: { points: extremes } })
    expect(wrapper.findAll('circle.point')).toHaveLength(3)
    expect(wrapper.find('path.line').exists()).toBe(true)
    const ticks = wrapper.findAll('.y-axis text').map((node) => node.text())
    expect(new Set(ticks).size).toBe(ticks.length)
    for (const node of wrapper.findAll('.y-axis text')) {
      expect(Number(node.attributes('x'))).toBeGreaterThanOrEqual(0)
    }
  })

  it('truncates a long x label but keeps the full text in <title>', () => {
    const wrapper = mount(SvgLineChart, {
      props: { points: [{ label: longLabel, value: 1 }] },
    })
    const label = wrapper.find('.x-axis text')
    expect(label.find('title').text()).toBe(longLabel)
    expect(label.html()).toContain('…')
  })
})

describe('SvgPieChart', () => {
  it('renders an empty state for zero rows', () => {
    const wrapper = mount(SvgPieChart, { props: { points: [] } })
    expect(wrapper.text()).toContain('暂无数据')
    expect(wrapper.find('svg').exists()).toBe(false)
  })

  it('renders a single value as a full circle', () => {
    const wrapper = mount(SvgPieChart, { props: { points: [{ label: 'only', value: 5 }] } })
    expect(wrapper.findAll('circle.slice')).toHaveLength(1)
    expect(wrapper.findAll('path.slice')).toHaveLength(0)
  })

  it('renders one arc per category for extreme values and ignores negatives', () => {
    const wrapper = mount(SvgPieChart, { props: { points: extremes } })
    expect(wrapper.findAll('path.slice')).toHaveLength(2)
    // A pie cannot represent negatives: they are skipped, not drawn as arcs.
    expect(wrapper.text()).not.toContain('negative')
  })

  it('truncates a long legend label but keeps the full text in the title attribute', () => {
    const wrapper = mount(SvgPieChart, {
      props: { points: [{ label: longLabel, value: 1 }] },
    })
    const legend = wrapper.find('.legend-label')
    expect(legend.attributes('title')).toBe(longLabel)
    expect(legend.text()).toContain('…')
  })
})
