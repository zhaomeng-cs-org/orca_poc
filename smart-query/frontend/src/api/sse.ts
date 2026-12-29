/**
 * Minimal SSE client built on fetch + ReadableStream.
 *
 * EventSource cannot be used: the turn endpoint is POST and needs an
 * Authorization header. The parser is incremental, so a frame split across
 * chunks (or CRLF terminators) is handled the same as a whole frame.
 */

import { ApiError } from './client'

export interface SseFrame {
  event: string
  /** null for heartbeats/comments; a ping carries no data line. */
  data: string | null
}

/** Incremental text/event-stream frame decoder. */
export class SseParser {
  private buffer = ''

  push(chunk: string): SseFrame[] {
    this.buffer += chunk
    return this.drain(false)
  }

  flush(): SseFrame[] {
    return this.drain(true)
  }

  private drain(final: boolean): SseFrame[] {
    const frames: SseFrame[] = []
    // Normalise CRLF/CR so a frame boundary is always "\n\n".
    this.buffer = this.buffer.replace(/\r\n?/g, '\n')
    let boundary = this.buffer.indexOf('\n\n')
    while (boundary !== -1) {
      const raw = this.buffer.slice(0, boundary)
      this.buffer = this.buffer.slice(boundary + 2)
      const frame = parseFrame(raw)
      if (frame) frames.push(frame)
      boundary = this.buffer.indexOf('\n\n')
    }
    if (final && this.buffer.trim() !== '') {
      const frame = parseFrame(this.buffer)
      if (frame) frames.push(frame)
      this.buffer = ''
    }
    return frames
  }
}

function parseFrame(raw: string): SseFrame | null {
  let event = ''
  const dataLines: string[] = []
  for (const line of raw.split('\n')) {
    if (line === '' || line.startsWith(':')) continue
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') event = value
    else if (field === 'data') dataLines.push(value)
  }
  if (event === '' && dataLines.length === 0) return null
  return { event: event || 'message', data: dataLines.length ? dataLines.join('\n') : null }
}

export interface SseStreamHandlers {
  /** Return false to stop reading (e.g. after a terminal event). */
  onFrame: (frame: SseFrame) => boolean | void
  onPing?: () => void
}

/**
 * POST a JSON body and consume the response as text/event-stream.
 *
 * `any` deliberately does not appear here: the non-2xx body is parsed as
 * `unknown` and validated before the ApiError envelope is read.
 */
export async function postSse(
  url: string,
  init: { body: unknown; token: string | null; signal: AbortSignal },
  handlers: SseStreamHandlers,
): Promise<void> {
  const headers: Record<string, string> = {
    Accept: 'text/event-stream',
    'Content-Type': 'application/json',
  }
  if (init.token) headers.Authorization = `Bearer ${init.token}`

  const response = await fetch(url, {
    method: 'POST',
    headers,
    body: JSON.stringify(init.body),
    signal: init.signal,
  })

  if (!response.ok) {
    const text = await response.text()
    throw toApiError(response.status, text)
  }
  if (!response.body) {
    throw new ApiError('SMQ-COMMON-500', '响应没有可读事件流', response.status)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder('utf-8')
  const parser = new SseParser()
  let stopped = false
  try {
    while (!stopped) {
      const { done, value } = await reader.read()
      if (done) break
      const chunk = decoder.decode(value, { stream: true })
      for (const frame of parser.push(chunk)) {
        if (frame.event === 'ping' && frame.data === null) {
          handlers.onPing?.()
          continue
        }
        if (handlers.onFrame(frame) === false) {
          stopped = true
          break
        }
      }
    }
    if (!stopped) {
      for (const frame of parser.flush()) {
        if (frame.event === 'ping' && frame.data === null) {
          handlers.onPing?.()
          continue
        }
        if (handlers.onFrame(frame) === false) break
      }
    }
  } finally {
    if (stopped) await reader.cancel().catch(() => undefined)
    else reader.releaseLock()
  }
}

function toApiError(status: number, text: string): ApiError {
  try {
    const parsed: unknown = JSON.parse(text)
    if (typeof parsed === 'object' && parsed !== null && 'error' in parsed) {
      const error = (parsed as { error: unknown }).error
      if (typeof error === 'object' && error !== null) {
        const record = error as Record<string, unknown>
        if (typeof record.code === 'string' && typeof record.message === 'string') {
          return new ApiError(
            record.code,
            record.message,
            status,
            isRecord(record.details) ? record.details : {},
            typeof record.trace_id === 'string' ? record.trace_id : '',
          )
        }
      }
    }
  } catch {
    // Fall through to the generic error below.
  }
  return new ApiError('SMQ-COMMON-500', `HTTP ${status}`, status)
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}
