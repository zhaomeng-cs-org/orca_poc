/**
 * Hand-written strict types for the SSE payloads.
 *
 * OpenAPI describes the REST endpoints only; the event stream has its own
 * committed contract in docs/openapi/sse.json (event names/order/required
 * fields come from src/api/generated/sse.ts). These interfaces describe the
 * payload bodies so the renderer never falls back to `any`.
 */

export interface SseEnvelope {
  /** Starts at 0 and increases by exactly 1 per data frame. */
  seq: number
  /** Stable within one turn; every frame of a turn repeats the same value. */
  turn_id: string
}

export interface AcceptedEvent extends SseEnvelope {
  release_id: string
}

export interface IntentEntity {
  [key: string]: unknown
}

export interface IntentEvent extends SseEnvelope {
  intent: string
  confidence: number
  entities: IntentEntity[]
  ambiguity: IntentEntity[]
}

export interface SemanticHitsEvent extends SseEnvelope {
  tables: { id: string; name: string }[]
  metrics: { code: string; name: string }[]
  columns: string[]
}

export interface SqlDraftEvent extends SseEnvelope {
  sql: string
  dialect: string
}

export type PolicyType = 'row_filter' | 'column_mask' | 'limit'

export interface AppliedPolicy {
  type: PolicyType
  detail: Record<string, unknown>
}

export interface SqlCheckedEvent extends SseEnvelope {
  sql_rewritten: string
  applied_policies: AppliedPolicy[]
  warnings: string[]
}

export interface PreviewColumn {
  name: string
  type: string
}

/** Cells arrive JSON-encoded; Decimal is a string and NULL is null. */
export type PreviewCell = string | number | boolean | null

export interface RowsPreviewEvent extends SseEnvelope {
  columns: PreviewColumn[]
  rows: PreviewCell[][]
  row_count: number
  truncated: boolean
}

export interface ChartSeries {
  name: string
  data: PreviewCell[]
}

export interface ChartSpecEvent extends SseEnvelope {
  chart_type: string
  x: string | null
  y: string | null
  series: ChartSeries[]
  reason: string
}

export interface DoneEvent extends SseEnvelope {
  latency_ms: number
  usage: Record<string, unknown>
}

/** An `error` event embeds the same code/message/trace_id shape as REST. */
export interface StreamErrorEvent extends SseEnvelope {
  code: string
  message: string
  details: Record<string, unknown>
  recoverable: boolean
  suggested_action: string | null
}

export interface ClarifyEvent extends SseEnvelope {
  question: string
  options: string[]
  field: string
}

export type SsePayload =
  | AcceptedEvent
  | IntentEvent
  | SemanticHitsEvent
  | SqlDraftEvent
  | SqlCheckedEvent
  | RowsPreviewEvent
  | ChartSpecEvent
  | DoneEvent
  | StreamErrorEvent
  | ClarifyEvent
