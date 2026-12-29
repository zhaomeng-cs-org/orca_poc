import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ApiErrorAlert from '../ApiErrorAlert.vue'
import GateReport from '../GateReport.vue'
import type { UiError } from '@/utils/adminErrors'

describe('GateReport', () => {
  const details = {
    errors: [
      { resource_type: 'metric', identifier: 'gmv', rule: 'gate_1', message: 'unknown table t' },
      { resource_type: 'datasource', identifier: 'main', rule: 'gate_2', message: 'probe failed' },
      { resource_type: 'column', identifier: 'phone', rule: 'gate_3', message: 'mask missing' },
      { resource_type: 'metric', identifier: 'gmv', rule: 'gate_4', message: 'owner missing' },
      { resource_type: 'activation', identifier: 'group:ops', rule: 'gate_5', message: 'no role' },
    ],
    warnings: [{ resource_type: 'table', identifier: 't1', rule: 'gate_1', message: 'no columns' }],
    gates: [
      {
        gate: 'gate_1',
        name: 'semantic_integrity',
        status: 'fail',
        error_count: 1,
        warning_count: 1,
      },
    ],
  }

  it('renders every gate violation instead of only the first', () => {
    const wrapper = mount(GateReport, { props: { details } })
    const text = wrapper.text()
    expect(text).toContain('unknown table t')
    expect(text).toContain('probe failed')
    expect(text).toContain('mask missing')
    expect(text).toContain('owner missing')
    expect(text).toContain('no role')
    expect(wrapper.findAll('.violations li')).toHaveLength(5)
  })

  it('names all five gates even when the response omits summaries', () => {
    const wrapper = mount(GateReport, { props: { details } })
    const summary = wrapper.findAll('.summary li')
    expect(summary).toHaveLength(5)
    expect(wrapper.text()).toContain('gate_5')
    expect(wrapper.text()).toContain('激活目标')
  })
})

describe('ApiErrorAlert', () => {
  const error: UiError = {
    code: 'SMQ-COMMON-503',
    message: '服务暂不可用',
    traceId: 'trace-123',
    details: {
      field_errors: [{ field: 'port', message: 'must be <= 65535', type: 'less_than_equal' }],
    },
    status: 503,
  }

  it('renders code, field errors, trace_id and a retry action', async () => {
    const wrapper = mount(ApiErrorAlert, { props: { error } })
    expect(wrapper.text()).toContain('SMQ-COMMON-503')
    expect(wrapper.text()).toContain('port')
    expect(wrapper.text()).toContain('trace-123')
    const retry = wrapper.findAll('button').find((button) => button.text() === '重试')
    expect(retry).toBeTruthy()
    await retry?.trigger('click')
    expect(wrapper.emitted('retry')).toHaveLength(1)
  })

  it('does not offer a retry for validation failures', () => {
    const wrapper = mount(ApiErrorAlert, {
      props: { error: { ...error, status: 422, code: 'SMQ-COMMON-422' } },
    })
    expect(wrapper.findAll('button')).toHaveLength(0)
    expect(wrapper.text()).toContain('trace-123')
  })
})
