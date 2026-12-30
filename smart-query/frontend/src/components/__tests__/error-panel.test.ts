/**
 * The 422 envelope is shared by validation failures and "datasource not
 * available"; only details.reason distinguishes them. Asking users must see a
 * Chinese, actionable headline instead of the backend's English message.
 */
import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import ErrorPanel from '../ErrorPanel.vue'
import type { ClientError } from '@/composables/useTurnStream'

function clientError(reason: string): ClientError {
  return {
    code: 'SMQ-COMMON-422',
    message: 'Datasource is not available for queries',
    traceId: 'trace-1',
    details: { reason },
    status: 422,
  }
}

describe('ErrorPanel datasource availability mapping', () => {
  it('explains an unverified datasource in Chinese', () => {
    const wrapper = mount(ErrorPanel, { props: { error: clientError('datasource_unverified') } })
    const text = wrapper.text()
    expect(text).toContain('SMQ-COMMON-422')
    expect(text).toContain('尚未通过真实实例验证')
    expect(text).not.toContain('Datasource is not available for queries')
  })

  it('explains a failed probe in Chinese', () => {
    const wrapper = mount(ErrorPanel, { props: { error: clientError('datasource_probe_failed') } })
    expect(wrapper.text()).toContain('最近一次探测失败')
  })

  it('leaves unrelated 422 messages untouched', () => {
    const wrapper = mount(ErrorPanel, { props: { error: clientError('turn_not_exportable') } })
    expect(wrapper.text()).toContain('Datasource is not available for queries')
  })
})
