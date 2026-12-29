/**
 * One-turn SSE state machine.
 *
 * Responsibilities:
 *  - POST the turn and parse the stream (see api/sse.ts; no EventSource);
 *  - enforce the generated contract: seq starts at 0, advances by exactly 1,
 *    every frame repeats the turn_id of the first frame, required fields exist;
 *  - detect a silent connection (>3 heartbeat periods without any frame);
 *  - stop reading on done/error/clarify and never replay a turn automatically.
 *
 * A protocol violation is surfaced as `protocol_error` (red turn card) instead
 * of being dropped or silently retried.
 */

import { computed, onBeforeUnmount, ref } from 'vue'

import { serviceUrl, ApiError } from '@/api/client'
import { postSse } from '@/api/sse'
import {
  SSE_ENVELOPE_FIELDS,
  SSE_EVENTS,
  SSE_REQUIRED_FIELDS,
  SSE_SEQ_START,
  SSE_TERMINAL_EVENTS,
  type SseEventName,
} from '@/api/generated/sse'
import { useAuthStore } from '@/stores/auth'
import type {
  AcceptedEvent,
  ChartSpecEvent,
  ClarifyEvent,
  DoneEvent,
  IntentEvent,
  RowsPreviewEvent,
  SemanticHitsEvent,
  SqlCheckedEvent,
  SqlDraftEvent,
  StreamErrorEvent,
} from '@/types/sse'

export const HEARTBEAT_INTERVAL_MS = 15_000
/** Three missed heartbeat periods mean the stream is probably dead. */
export const STALE_AFTER_MS = HEARTBEAT_INTERVAL_MS * 3

export type TurnPhase =
  'idle' | 'streaming' | 'done' | 'error' | 'clarify' | 'protocol_error' | 'cancelled'

export interface ClientError {
  code: string
  message: string
  traceId: string
  details: Record<string, unknown>
  status: number
}

export interface QueryTurn {
  question: string
  clarification: string | null
  status: TurnPhase
  turnId: string | null
  accepted: AcceptedEvent | null
  intent: IntentEvent | null
  semanticHits: SemanticHitsEvent | null
  sqlDraft: SqlDraftEvent | null
  sqlChecked: SqlCheckedEvent | null
  rowsPreview: RowsPreviewEvent | null
  chartSpec: ChartSpecEvent | null
  done: DoneEvent | null
  streamError: StreamErrorEvent | null
  clarify: ClarifyEvent | null
  protocolError: string | null
  clientError: ClientError | null
  lastSeq: number
  startedAt: number
  lastActivityAt: number
  eventNames: SseEventName[]
}

function newTurn(question: string, clarification: string | null): QueryTurn {
  const now = Date.now()
  return {
    question,
    clarification,
    status: 'streaming',
    turnId: null,
    accepted: null,
    intent: null,
    semanticHits: null,
    sqlDraft: null,
    sqlChecked: null,
    rowsPreview: null,
    chartSpec: null,
    done: null,
    streamError: null,
    clarify: null,
    protocolError: null,
    clientError: null,
    lastSeq: SSE_SEQ_START - 1,
    startedAt: now,
    lastActivityAt: now,
    eventNames: [],
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

export function useTurnStream() {
  const auth = useAuthStore()
  const current = ref<QueryTurn | null>(null)
  const now = ref(Date.now())
  let controller: AbortController | null = null
  let ticker: ReturnType<typeof setInterval> | null = null

  const isStreaming = computed(() => current.value?.status === 'streaming')
  const isStale = computed(() => {
    const turn = current.value
    return (
      turn !== null &&
      turn.status === 'streaming' &&
      now.value - turn.lastActivityAt > STALE_AFTER_MS
    )
  })

  function startTicker(): void {
    stopTicker()
    ticker = setInterval(() => {
      now.value = Date.now()
      if (current.value && current.value.status !== 'streaming') stopTicker()
    }, 1_000)
  }

  function stopTicker(): void {
    if (ticker !== null) {
      clearInterval(ticker)
      ticker = null
    }
  }

  /** Validate the envelope and return the typed payload for dispatch. */
  function acceptFrame(turn: QueryTurn, eventName: string, raw: string): boolean {
    if (
      !(SSE_TERMINAL_EVENTS as readonly string[]).includes(eventName) &&
      !Object.values(SSE_EVENTS).includes(eventName as SseEventName)
    ) {
      turn.protocolError = `未知事件名：${eventName}`
      return false
    }
    let parsed: unknown
    try {
      parsed = JSON.parse(raw)
    } catch {
      turn.protocolError = `事件 ${eventName} 的 data 不是合法 JSON`
      return false
    }
    if (!isRecord(parsed)) {
      turn.protocolError = `事件 ${eventName} 的 data 不是对象`
      return false
    }
    // `parsed` is now a plain record; no `any` crosses the parse boundary.
    const envelope = parsed as Record<string, unknown>
    for (const field of SSE_ENVELOPE_FIELDS) {
      if (!(field in envelope)) {
        turn.protocolError = `事件 ${eventName} 缺少传输字段 ${field}`
        return false
      }
    }
    if (typeof envelope.seq !== 'number' || !Number.isInteger(envelope.seq)) {
      turn.protocolError = `事件 ${eventName} 的 seq 不是整数`
      return false
    }
    if (typeof envelope.turn_id !== 'string' || envelope.turn_id === '') {
      turn.protocolError = `事件 ${eventName} 的 turn_id 缺失`
      return false
    }
    if (turn.turnId === null) {
      turn.turnId = envelope.turn_id
    } else if (turn.turnId !== envelope.turn_id) {
      turn.protocolError = `事件 ${eventName} 的 turn_id 与当前轮不一致`
      return false
    }
    const expected = turn.lastSeq + 1
    if (envelope.seq !== expected) {
      turn.protocolError = `事件 ${eventName} 的 seq 乱序：期望 ${expected}，收到 ${envelope.seq}`
      return false
    }
    const required = SSE_REQUIRED_FIELDS[eventName as SseEventName]
    for (const field of required) {
      if (!(field in envelope)) {
        turn.protocolError = `事件 ${eventName} 缺少必填字段 ${field}`
        return false
      }
    }
    turn.lastSeq = envelope.seq
    turn.lastActivityAt = Date.now()
    turn.eventNames.push(eventName as SseEventName)
    dispatch(turn, eventName as SseEventName, envelope)
    return true
  }

  function dispatch(turn: QueryTurn, eventName: SseEventName, data: Record<string, unknown>): void {
    switch (eventName) {
      case SSE_EVENTS.accepted:
        turn.accepted = data as unknown as AcceptedEvent
        break
      case SSE_EVENTS.intent:
        turn.intent = data as unknown as IntentEvent
        break
      case SSE_EVENTS.semantic_hits:
        turn.semanticHits = data as unknown as SemanticHitsEvent
        break
      case SSE_EVENTS.sql_draft:
        turn.sqlDraft = data as unknown as SqlDraftEvent
        break
      case SSE_EVENTS.sql_checked:
        turn.sqlChecked = data as unknown as SqlCheckedEvent
        break
      case SSE_EVENTS.rows_preview:
        turn.rowsPreview = data as unknown as RowsPreviewEvent
        break
      case SSE_EVENTS.chart_spec:
        turn.chartSpec = data as unknown as ChartSpecEvent
        break
      case SSE_EVENTS.done:
        turn.done = data as unknown as DoneEvent
        turn.status = 'done'
        break
      case SSE_EVENTS.error:
        turn.streamError = data as unknown as StreamErrorEvent
        turn.status = 'error'
        break
      case SSE_EVENTS.clarify:
        turn.clarify = data as unknown as ClarifyEvent
        turn.status = 'clarify'
        break
    }
  }

  async function submit(
    sessionId: string,
    question: string,
    clarification: string | null,
  ): Promise<void> {
    cancel(false)
    const turn = newTurn(question, clarification)
    current.value = turn
    startTicker()
    const abort = new AbortController()
    controller = abort
    try {
      await postSse(
        serviceUrl('query', `/sessions/${sessionId}/turns`),
        {
          body: clarification ? { question, clarification } : { question },
          token: auth.token,
          signal: abort.signal,
        },
        {
          onPing: () => {
            turn.lastActivityAt = Date.now()
          },
          onFrame: (frame) => {
            if (frame.data === null) {
              turn.protocolError = `事件 ${frame.event} 没有 data`
              turn.status = 'protocol_error'
              return false
            }
            if (!acceptFrame(turn, frame.event, frame.data)) {
              turn.status = 'protocol_error'
              return false
            }
            return turn.status === 'streaming'
          },
        },
      )
      if (turn.status === 'streaming') {
        // The server closed the stream without a terminal event.
        turn.status = 'error'
        turn.clientError = {
          code: 'SMQ-CLIENT-STREAM-CLOSED',
          message: '连接在终态事件前结束，请重新提问',
          traceId: '',
          details: {},
          status: 0,
        }
      }
    } catch (cause) {
      if (abort.signal.aborted) {
        if (turn.status === 'streaming') turn.status = 'cancelled'
      } else if (cause instanceof ApiError) {
        turn.status = 'error'
        turn.clientError = {
          code: cause.code,
          message: cause.message,
          traceId: cause.traceId,
          details: cause.details,
          status: cause.status,
        }
      } else {
        turn.status = 'error'
        turn.clientError = {
          code: 'SMQ-CLIENT-NETWORK',
          message: cause instanceof Error ? cause.message : '网络错误',
          traceId: '',
          details: {},
          status: 0,
        }
      }
    } finally {
      if (turn.status === 'protocol_error') {
        // Mark the turn red and close the socket; the events seen so far stay.
        abort.abort()
      }
      if (controller === abort) controller = null
      stopTicker()
      now.value = Date.now()
    }
  }

  function cancel(markCancelled = true): void {
    if (controller !== null) {
      controller.abort()
      controller = null
    }
    if (markCancelled && current.value && current.value.status === 'streaming') {
      current.value.status = 'cancelled'
    }
    stopTicker()
  }

  onBeforeUnmount(() => {
    cancel()
  })

  return { current, isStreaming, isStale, submit, cancel }
}
