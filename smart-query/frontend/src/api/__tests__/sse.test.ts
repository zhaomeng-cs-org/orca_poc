/** Incremental SSE frame parsing across chunk and CRLF boundaries. */
import { describe, expect, it } from 'vitest'

import { SseParser } from '../sse'

describe('SseParser', () => {
  it('parses frames split across arbitrary chunks', () => {
    const parser = new SseParser()
    const frames = [
      ...parser.push('event: accepted\ndata: {"seq":0,'),
      ...parser.push('"turn_id":"t"}\n\nevent: ping\n\n'),
      ...parser.push('event: done\ndata: {"seq":1,"turn_id":"t"}\n\n'),
    ]
    expect(frames).toEqual([
      { event: 'accepted', data: '{"seq":0,"turn_id":"t"}' },
      { event: 'ping', data: null },
      { event: 'done', data: '{"seq":1,"turn_id":"t"}' },
    ])
  })

  it('normalises CRLF separators and joins multi-line data', () => {
    const parser = new SseParser()
    const frames = parser.push('event: error\r\ndata: {"a":1,\r\ndata: "b":2}\r\n\r\n')
    expect(frames).toEqual([{ event: 'error', data: '{"a":1,\n"b":2}' }])
  })

  it('keeps a trailing frame until flushed', () => {
    const parser = new SseParser()
    expect(parser.push('event: done\ndata: {"seq":0}')).toEqual([])
    expect(parser.flush()).toEqual([{ event: 'done', data: '{"seq":0}' }])
  })
})
