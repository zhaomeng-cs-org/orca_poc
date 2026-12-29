/** The frontend's event names come from docs/openapi/sse.json, not literals. */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { describe, expect, it } from 'vitest'

import {
  SSE_EVENTS,
  SSE_EVENT_ORDER,
  SSE_PING_EVENT,
  SSE_TERMINAL_EVENTS,
} from '@/api/generated/sse'

const artifact = JSON.parse(
  readFileSync(resolve(process.cwd(), '..', 'docs', 'openapi', 'sse.json'), 'utf8'),
) as {
  event_order: string[]
  terminal_events: string[]
  ping: { event: string }
}

const streamSource = readFileSync(
  resolve(process.cwd(), 'src', 'composables', 'useTurnStream.ts'),
  'utf8',
)
const viewSource = readFileSync(resolve(process.cwd(), 'src', 'views', 'QueryView.vue'), 'utf8')

describe('generated SSE contract', () => {
  it('matches docs/openapi/sse.json', () => {
    expect([...SSE_EVENT_ORDER]).toEqual(artifact.event_order)
    expect([...SSE_TERMINAL_EVENTS]).toEqual(artifact.terminal_events)
    expect(SSE_PING_EVENT).toBe(artifact.ping.event)
    expect(SSE_EVENTS).toEqual(Object.fromEntries(artifact.event_order.map((name) => [name, name])))
  })

  it('is the only source of event names in the stream and page', () => {
    for (const source of [streamSource, viewSource]) {
      expect(source).toContain("from '@/api/generated/sse'")
      for (const name of artifact.event_order) {
        // Event names must not be spelled inline (status words are separate).
        expect(source.includes(`event: '${name}'`)).toBe(false)
        expect(source.includes(`frame.event === '${name}'`)).toBe(false)
      }
    }
  })
})
