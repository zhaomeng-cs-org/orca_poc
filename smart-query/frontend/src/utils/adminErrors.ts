/**
 * Rendering helpers for the unified error envelope.
 *
 * All admin pages branch on the same `{code,message,trace_id,fields}` shape;
 * these functions turn transport errors and gate/import payloads into plain
 * view models so templates stay declarative and unit-testable.
 */
import { ApiError, type FieldError } from '@/api/client'
import type { ValidationIssue } from '@/api/admin'

export interface UiError {
  code: string
  message: string
  traceId: string
  details: Record<string, unknown>
  status: number
}

export function toUiError(cause: unknown): UiError {
  if (cause instanceof ApiError) {
    return {
      code: cause.code,
      message: cause.message,
      traceId: cause.traceId,
      details: cause.details,
      status: cause.status,
    }
  }
  return {
    code: 'SMQ-CLIENT-NETWORK',
    message: cause instanceof Error ? cause.message : '网络错误',
    traceId: '',
    details: {},
    status: 0,
  }
}

/** Disconnect, timeout, 429 and 503 are worth a retry; validation is not. */
export function isRetryable(error: UiError | null): boolean {
  if (!error) return false
  return error.status === 0 || error.status === 429 || error.status === 503
}

export function fieldErrorsOf(details: Record<string, unknown>): FieldError[] {
  const raw = details.field_errors
  if (!Array.isArray(raw)) return []
  return raw.filter(
    (item): item is FieldError =>
      typeof item === 'object' &&
      item !== null &&
      'field' in item &&
      'message' in item &&
      typeof (item as Record<string, unknown>).field === 'string' &&
      typeof (item as Record<string, unknown>).message === 'string',
  )
}

function issuesOf(details: Record<string, unknown>): ValidationIssue[] {
  const raw = details.errors
  if (!Array.isArray(raw)) return []
  return raw.filter(
    (item): item is ValidationIssue =>
      typeof item === 'object' &&
      item !== null &&
      'path' in item &&
      'message' in item &&
      typeof (item as Record<string, unknown>).path === 'string' &&
      typeof (item as Record<string, unknown>).message === 'string',
  )
}

/** A parsed issue path: `tables.csv[2].business_name` or a `resource:key` path. */
export interface IssueLocation {
  kind: 'row' | 'resource' | 'file'
  source: string
  /** Zero-based data row; the UI shows `row + 1` as the line. */
  row: number | null
  field: string
}

export function locateIssue(path: string): IssueLocation {
  const rowMatch = /^(.*\.csv)\[(\d+)\](?:\.(.+))?$/.exec(path)
  if (rowMatch) {
    return {
      kind: 'row',
      source: rowMatch[1] ?? path,
      row: Number(rowMatch[2]),
      field: rowMatch[3] ?? '',
    }
  }
  const resourceMatch = /^([a-z_]+):(.+)$/.exec(path)
  if (resourceMatch) {
    return {
      kind: 'resource',
      source: resourceMatch[1] ?? '',
      row: null,
      field: resourceMatch[2] ?? '',
    }
  }
  return { kind: 'file', source: path, row: null, field: '' }
}

function asString(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

// ---------------------------------------------------------------------------
// import errors: 413 / 415 / 422 are explained separately
// ---------------------------------------------------------------------------
export type ImportErrorKind = 'too_large' | 'unsupported_type' | 'validation' | 'other'

export interface ImportErrorView {
  kind: ImportErrorKind
  title: string
  hint: string
  issues: ValidationIssue[]
  fieldErrors: FieldError[]
  /** Extra scalar details (max_bytes/size/supported) worth showing verbatim. */
  extra: Record<string, unknown>
}

export function describeImportError(error: UiError): ImportErrorView {
  const issues = issuesOf(error.details)
  const fields = fieldErrorsOf(error.details)
  if (error.status === 413) {
    return {
      kind: 'too_large',
      title: '文件超过大小上限（413）',
      hint: '请拆分或压缩后重新上传；单个文件上限 5 MiB。',
      issues,
      fieldErrors: fields,
      extra: pick(error.details, ['max_bytes', 'size']),
    }
  }
  if (error.status === 415) {
    return {
      kind: 'unsupported_type',
      title: '不支持的请求内容（415）',
      hint: '仅支持 .yaml/.yml/.csv 文件，或 JSON 导入体（application/json）。',
      issues,
      fieldErrors: fields,
      extra: pick(error.details, ['supported']),
    }
  }
  if (error.status === 422) {
    return {
      kind: 'validation',
      title: '内容校验失败（422）',
      hint: '按下方路径逐条修复后重试，未做任何写入。',
      issues,
      fieldErrors: fields,
      extra: {},
    }
  }
  return {
    kind: 'other',
    title: '导入失败',
    hint: '请检查网络或联系管理员，trace_id 可供排查。',
    issues,
    fieldErrors: fields,
    extra: {},
  }
}

function pick(source: Record<string, unknown>, keys: string[]): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const key of keys) {
    if (source[key] !== undefined) out[key] = source[key]
  }
  return out
}

/** HTTP 200 import responses can still report `errors`/`warnings`. */
export function importResultIssues(details: { errors?: ValidationIssue[] }): ValidationIssue[] {
  return details.errors ?? []
}

// ---------------------------------------------------------------------------
// release gates and activation conflicts
// ---------------------------------------------------------------------------
export const GATE_LABELS: Record<string, string> = {
  gate_1: '语义完整性',
  gate_2: '数据源只读探测',
  gate_3: 'PII 脱敏',
  gate_4: '指标治理',
  gate_5: '激活目标',
}

export interface GateViolation {
  resourceType: string
  identifier: string
  rule: string
  ruleLabel: string
  message: string
}

export interface GateSummaryView {
  gate: string
  name: string
  status: string
  errorCount: number
  warningCount: number
}

export interface GateReport {
  violations: GateViolation[]
  warnings: GateViolation[]
  summaries: GateSummaryView[]
  /** One entry per backend gate definition, so none is silently missing. */
  gates: string[]
}

function violationsOf(raw: unknown): GateViolation[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter(
      (item): item is Record<string, unknown> =>
        typeof item === 'object' && item !== null && 'rule' in item,
    )
    .map((item) => {
      const rule = asString(item.rule)
      return {
        resourceType: asString(item.resource_type),
        identifier: asString(item.identifier),
        rule,
        ruleLabel: GATE_LABELS[rule] ?? rule,
        message: asString(item.message),
      }
    })
}

export function gateReport(details: Record<string, unknown>): GateReport {
  const summaries: GateSummaryView[] = Array.isArray(details.gates)
    ? details.gates
        .filter(
          (item): item is Record<string, unknown> =>
            typeof item === 'object' && item !== null && 'gate' in item,
        )
        .map((item) => ({
          gate: asString(item.gate),
          name: asString(item.name),
          status: asString(item.status),
          errorCount: Number(item.error_count ?? 0),
          warningCount: Number(item.warning_count ?? 0),
        }))
    : []
  const violations = violationsOf(details.errors)
  const warnings = violationsOf(details.warnings)
  // Always render the five canonical gates even if a response omits `gates`.
  const gates = Object.keys(GATE_LABELS)
  return { violations, warnings, summaries, gates }
}

export interface ConflictInfo {
  targetType: string
  targetKey: string
  attempted: string
  currentReleaseId: string
  suggestedAction: string
}

/**
 * 409 SMQ-REL-004 carries `details.conflict_on`. The backend names the losing
 * release `release_id`; older prose calls it `attempted`, so accept both.
 */
export function conflictInfo(details: Record<string, unknown>): ConflictInfo | null {
  const raw = details.conflict_on
  if (typeof raw !== 'object' || raw === null) return null
  const conflict = raw as Record<string, unknown>
  return {
    targetType: asString(conflict.target_type),
    targetKey: asString(conflict.target_key),
    attempted: asString(conflict.attempted) || asString(conflict.release_id),
    currentReleaseId: asString(conflict.current_release_id),
    suggestedAction: asString(details.suggested_action) || '请重新加载当前激活状态后再试。',
  }
}

/** Short display form of a sha256 canonical hash, with the full value kept. */
export function shortHash(hash: string, length = 12): string {
  return hash.length <= length ? hash : `${hash.slice(0, length)}…`
}
