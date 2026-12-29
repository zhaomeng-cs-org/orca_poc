import { describe, expect, it } from 'vitest'

import {
  conflictInfo,
  describeImportError,
  gateReport,
  locateIssue,
  shortHash,
  toUiError,
} from '@/utils/adminErrors'

describe('issue locations', () => {
  it('maps CSV row/field paths to a line and field', () => {
    expect(locateIssue('tables.csv[2].business_name')).toEqual({
      kind: 'row',
      source: 'tables.csv',
      row: 2,
      field: 'business_name',
    })
    expect(locateIssue('columns.csv[0]')).toMatchObject({ kind: 'row', row: 0, field: '' })
  })

  it('maps validation resource paths', () => {
    const path = ['metric', 'revenue'].join(':')
    expect(locateIssue(path)).toEqual({
      kind: 'resource',
      source: 'metric',
      row: null,
      field: 'revenue',
    })
  })

  it('falls back to the bare path', () => {
    expect(locateIssue('file')).toEqual({ kind: 'file', source: 'file', row: null, field: '' })
  })
})

describe('gate report', () => {
  const details = {
    errors: [
      { resource_type: 'metric', identifier: 'gmv', rule: 'gate_1', message: 'bad ref' },
      { resource_type: 'datasource', identifier: 'main', rule: 'gate_2', message: 'probe' },
      { resource_type: 'column', identifier: 'phone', rule: 'gate_3', message: 'mask' },
      { resource_type: 'metric', identifier: 'gmv', rule: 'gate_4', message: 'owner' },
      { resource_type: 'activation', identifier: 'tenant:x', rule: 'gate_5', message: 'target' },
    ],
    warnings: [{ resource_type: 'table', identifier: 't', rule: 'gate_1', message: 'warn' }],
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

  it('keeps every violation across all five gates, not just the first', () => {
    const report = gateReport(details)
    expect(report.gates).toEqual(['gate_1', 'gate_2', 'gate_3', 'gate_4', 'gate_5'])
    expect(report.violations).toHaveLength(5)
    expect(new Set(report.violations.map((item) => item.rule)).size).toBe(5)
    expect(report.warnings).toHaveLength(1)
  })

  it('labels rules from the canonical catalogue', () => {
    const report = gateReport(details)
    expect(report.violations.map((item) => item.ruleLabel)).toEqual([
      '语义完整性',
      '数据源只读探测',
      'PII 脱敏',
      '指标治理',
      '激活目标',
    ])
  })
})

describe('activation conflict', () => {
  it('accepts the backend release_id key as attempted', () => {
    const info = conflictInfo({
      conflict_on: {
        target_type: 'tenant',
        target_key: 'acme',
        release_id: 'r-attempted',
        current_release_id: 'r-current',
      },
      suggested_action: 'reload',
    })
    expect(info).toEqual({
      targetType: 'tenant',
      targetKey: 'acme',
      attempted: 'r-attempted',
      currentReleaseId: 'r-current',
      suggestedAction: 'reload',
    })
  })

  it('returns null when the envelope has no conflict_on', () => {
    expect(conflictInfo({ reason: 'activation_conflict' })).toBeNull()
  })
})

describe('import error grading', () => {
  const base = { traceId: 't', details: {}, status: 0, message: 'x' }

  it('grades 413 with the byte limits', () => {
    const view = describeImportError({
      ...base,
      code: 'SMQ-COMMON-413',
      status: 413,
      details: { max_bytes: 5242880, size: 9000000 },
    })
    expect(view.kind).toBe('too_large')
    expect(view.extra).toEqual({ max_bytes: 5242880, size: 9000000 })
  })

  it('grades 415 and 422 separately', () => {
    expect(describeImportError({ ...base, code: 'SMQ-COMMON-415', status: 415 }).kind).toBe(
      'unsupported_type',
    )
    const view = describeImportError({
      ...base,
      code: 'SMQ-SEM-003',
      status: 422,
      details: {
        errors: [
          {
            code: 'invalid_headers',
            path: 'tables.csv[1].code',
            message: 'missing',
            severity: 'error',
          },
        ],
        field_errors: [{ field: 'dry_run', message: 'bad bool', type: 'bool_parsing' }],
      },
    })
    expect(view.kind).toBe('validation')
    expect(view.issues).toHaveLength(1)
    expect(view.fieldErrors).toHaveLength(1)
  })
})

describe('ui error and hash', () => {
  it('normalises transport failures as retryable status 0', () => {
    const error = toUiError(new TypeError('Failed to fetch'))
    expect(error.status).toBe(0)
    expect(error.code).toBe('SMQ-CLIENT-NETWORK')
  })

  it('shortens a canonical hash without losing the prefix', () => {
    expect(shortHash('0123456789abcdef')).toBe('0123456789ab…')
    expect(shortHash('short')).toBe('short')
  })
})
