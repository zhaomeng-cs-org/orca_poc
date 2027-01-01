/**
 * Admin control-plane API (datasources, semantic layer, releases).
 *
 * Every entity/request type is taken from the generated OpenAPI artefact
 * (`npm run gen:api`); nothing here re-declares a contract shape.
 */
import type { components } from '@/api/generated/admin'
import { apiRequest } from './client'

type Schemas = components['schemas']

export type DatasourceRead = Schemas['DatasourceRead']
export type DatasourceCreate = Schemas['DatasourceCreate']
export type DatasourceUpdate = Schemas['DatasourceUpdate']
export type DatasourceList = Schemas['DatasourceList']
export type DatasourceTestRequest = Schemas['DatasourceTestRequest']
export type ProbeResponse = Schemas['ProbeResponse']
export type VerificationCheck = Schemas['VerificationCheck']
export type VerificationResponse = Schemas['VerificationResponse']

export type SemanticModelRead = Schemas['SemanticModelRead']
export type SemanticModelCreate = Schemas['SemanticModelCreate']
export type SemanticModelUpdate = Schemas['SemanticModelUpdate']
export type SemanticModelList = Schemas['SemanticModelList']
export type TableRead = Schemas['TableRead']
export type TableList = Schemas['TableList']
export type MetricRead = Schemas['MetricRead']
export type MetricCreate = Schemas['MetricCreate']
export type MetricUpdate = Schemas['MetricUpdate']
export type MetricList = Schemas['MetricList']
export type ValidationIssue = Schemas['ValidationIssue']
export type ValidationResponse = Schemas['ValidationResponse']
export type GraphResponse = Schemas['GraphResponse']
export type ImportResponse = Schemas['ImportResponse']

export type ReleaseRead = Schemas['ReleaseRead']
export type ReleaseCreate = Schemas['ReleaseCreate']
export type ReleaseList = Schemas['ReleaseList']
export type ReleasePublishRequest = Schemas['ReleasePublishRequest']
export type ReleasePublishResult = Schemas['ReleasePublishResult']
export type ReleaseRollbackRequest = Schemas['ReleaseRollbackRequest']
export type ReleaseRollbackResult = Schemas['ReleaseRollbackResult']
export type ActivationRead = Schemas['ActivationRead']

export type QueryHistoryItem = Schemas['QueryHistoryItem']
export type QueryHistoryList = Schemas['QueryHistoryList']
export type QueryHistoryDetail = Schemas['QueryHistoryDetail']
export type AuditQueryRead = Schemas['AuditQueryRead']
export type AuditQueryList = Schemas['AuditQueryList']
export type QuotaPolicyRead = Schemas['QuotaPolicyRead']
export type QuotaPolicyList = Schemas['QuotaPolicyList']
export type EffectiveQuotaRead = Schemas['EffectiveQuotaRead']
export type AgentConfigRead = Schemas['AgentConfigRead']
export type AgentConfigList = Schemas['AgentConfigList']
export type PromptTemplateRead = Schemas['PromptTemplateRead']
export type PromptTemplateList = Schemas['PromptTemplateList']

/** Backend `ImportRequest` has no OpenAPI body (the route parses it by hand). */
export interface ImportJsonBody {
  format: 'yaml' | 'csv'
  dry_run: boolean
  content?: string | null
  tables?: string | null
  columns?: string | null
  metrics?: string | null
}

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  const serialized = search.toString()
  return serialized ? `?${serialized}` : ''
}

// ---------------------------------------------------------------------------
// datasources
// ---------------------------------------------------------------------------
export function listDatasources(
  token: string,
  params: { limit?: number; offset?: number; dialect?: string; status?: string } = {},
): Promise<DatasourceList> {
  return apiRequest<DatasourceList>('admin', `/datasources${query(params)}`, { token })
}

export function getDatasource(token: string, id: string): Promise<DatasourceRead> {
  return apiRequest<DatasourceRead>('admin', `/datasources/${id}`, { token })
}

export function createDatasource(token: string, body: DatasourceCreate): Promise<DatasourceRead> {
  return apiRequest<DatasourceRead>('admin', '/datasources', { method: 'POST', body, token })
}

export function updateDatasource(
  token: string,
  id: string,
  body: DatasourceUpdate,
): Promise<DatasourceRead> {
  return apiRequest<DatasourceRead>('admin', `/datasources/${id}`, {
    method: 'PATCH',
    body,
    token,
  })
}

export function deleteDatasource(token: string, id: string): Promise<null> {
  return apiRequest<null>('admin', `/datasources/${id}`, { method: 'DELETE', token })
}

export function testDatasource(token: string, id: string): Promise<ProbeResponse> {
  return apiRequest<ProbeResponse>('admin', `/datasources/${id}/test`, {
    method: 'POST',
    token,
  })
}

export function verifyDatasource(token: string, id: string): Promise<VerificationResponse> {
  return apiRequest<VerificationResponse>('admin', `/datasources/${id}/verify`, {
    method: 'POST',
    token,
  })
}

export function testUnsavedDatasource(
  token: string,
  body: DatasourceTestRequest,
): Promise<ProbeResponse> {
  return apiRequest<ProbeResponse>('admin', '/datasources/test', {
    method: 'POST',
    body,
    token,
  })
}

// ---------------------------------------------------------------------------
// semantic models / tables / metrics
// ---------------------------------------------------------------------------
export function listSemanticModels(
  token: string,
  params: { limit?: number; offset?: number; name?: string } = {},
): Promise<SemanticModelList> {
  return apiRequest<SemanticModelList>('admin', `/semantic-models${query(params)}`, { token })
}

export function getSemanticModel(token: string, id: string): Promise<SemanticModelRead> {
  return apiRequest<SemanticModelRead>('admin', `/semantic-models/${id}`, { token })
}

export function createSemanticModel(
  token: string,
  body: SemanticModelCreate,
): Promise<SemanticModelRead> {
  return apiRequest<SemanticModelRead>('admin', '/semantic-models', {
    method: 'POST',
    body,
    token,
  })
}

export function updateSemanticModel(
  token: string,
  id: string,
  body: SemanticModelUpdate,
): Promise<SemanticModelRead> {
  return apiRequest<SemanticModelRead>('admin', `/semantic-models/${id}`, {
    method: 'PATCH',
    body,
    token,
  })
}

export function listTables(
  token: string,
  modelId: string,
  params: { limit?: number; offset?: number; name?: string } = {},
): Promise<TableList> {
  return apiRequest<TableList>('admin', `/semantic-models/${modelId}/tables${query(params)}`, {
    token,
  })
}

export function listMetrics(
  token: string,
  modelId: string,
  params: { limit?: number; offset?: number; code?: string } = {},
): Promise<MetricList> {
  return apiRequest<MetricList>('admin', `/semantic-models/${modelId}/metrics${query(params)}`, {
    token,
  })
}

export function createMetric(
  token: string,
  modelId: string,
  body: MetricCreate,
): Promise<MetricRead> {
  return apiRequest<MetricRead>('admin', `/semantic-models/${modelId}/metrics`, {
    method: 'POST',
    body,
    token,
  })
}

export function updateMetric(
  token: string,
  metricId: string,
  body: MetricUpdate,
): Promise<MetricRead> {
  return apiRequest<MetricRead>('admin', `/metrics/${metricId}`, {
    method: 'PATCH',
    body,
    token,
  })
}

export function validateModel(token: string, modelId: string): Promise<ValidationResponse> {
  return apiRequest<ValidationResponse>('admin', `/semantic-models/${modelId}/validate`, {
    method: 'POST',
    token,
  })
}

export function modelGraph(token: string, modelId: string): Promise<GraphResponse> {
  return apiRequest<GraphResponse>('admin', `/semantic-models/${modelId}/graph`, { token })
}

/**
 * Import YAML/CSV. `multipart` posts one `file` part plus `dry_run`; the JSON
 * transport posts the same content to the same URL as ImportRequest.
 */
export function importSemantic(
  token: string,
  modelId: string,
  options: { file?: File | null; dryRun: boolean } | { json: ImportJsonBody },
): Promise<ImportResponse> {
  const path = `/semantic-models/${modelId}/import`
  if ('json' in options) {
    return apiRequest<ImportResponse>('admin', path, {
      method: 'POST',
      body: options.json,
      token,
    })
  }
  const form = new FormData()
  form.set('dry_run', options.dryRun ? 'true' : 'false')
  if (options.file) form.set('file', options.file)
  return apiRequest<ImportResponse>('admin', path, { method: 'POST', formData: form, token })
}

// ---------------------------------------------------------------------------
// releases
// ---------------------------------------------------------------------------
export function listReleases(
  token: string,
  params: { limit?: number; offset?: number; status?: string } = {},
): Promise<ReleaseList> {
  return apiRequest<ReleaseList>('admin', `/releases${query(params)}`, { token })
}

export function getRelease(token: string, id: string): Promise<ReleaseRead> {
  return apiRequest<ReleaseRead>('admin', `/releases/${id}`, { token })
}

export function createRelease(token: string, body: ReleaseCreate): Promise<ReleaseRead> {
  return apiRequest<ReleaseRead>('admin', '/releases', { method: 'POST', body, token })
}

export function publishRelease(
  token: string,
  id: string,
  body: ReleasePublishRequest,
): Promise<ReleasePublishResult> {
  return apiRequest<ReleasePublishResult>('admin', `/releases/${id}/publish`, {
    method: 'POST',
    body,
    token,
  })
}

export function rollbackRelease(
  token: string,
  id: string,
  body: ReleaseRollbackRequest,
): Promise<ReleaseRollbackResult> {
  return apiRequest<ReleaseRollbackResult>('admin', `/releases/${id}/rollback`, {
    method: 'POST',
    body,
    token,
  })
}

export function getActiveRelease(
  token: string,
  targetType: string,
  targetKey?: string,
): Promise<ActivationRead> {
  return apiRequest<ActivationRead>(
    'admin',
    `/releases/active${query({ target_type: targetType, target_key: targetKey })}`,
    { token },
  )
}

// ---------------------------------------------------------------------------
// query history (read-only audit data)
// ---------------------------------------------------------------------------
export function listQueryHistory(
  token: string,
  params: {
    limit?: number
    cursor?: string
    user_id?: string
    datasource_id?: string
    status?: string
    started_at?: string
    ended_at?: string
    keyword?: string
  } = {},
): Promise<QueryHistoryList> {
  return apiRequest<QueryHistoryList>('admin', `/query-history${query(params)}`, { token })
}

export function getQueryHistory(token: string, turnId: string): Promise<QueryHistoryDetail> {
  return apiRequest<QueryHistoryDetail>('admin', `/query-history/${turnId}`, { token })
}

// ---------------------------------------------------------------------------
// audit query log (existing read-only endpoint)
// ---------------------------------------------------------------------------
export function listAuditQueries(
  token: string,
  params: {
    limit?: number
    offset?: number
    user_id?: string
    status?: string
    started_at?: string
    ended_at?: string
  } = {},
): Promise<AuditQueryList> {
  return apiRequest<AuditQueryList>('admin', `/audit/queries${query(params)}`, { token })
}

// ---------------------------------------------------------------------------
// quota policies + effective values
// ---------------------------------------------------------------------------
export function listQuotaPolicies(
  token: string,
  params: { limit?: number; offset?: number; subject_type?: string } = {},
): Promise<QuotaPolicyList> {
  return apiRequest<QuotaPolicyList>('admin', `/quota-policies${query(params)}`, { token })
}

export function effectiveQuota(
  token: string,
  params: { user_id?: string; role_keys?: string[]; period?: string } = {},
): Promise<EffectiveQuotaRead> {
  const search = new URLSearchParams()
  if (params.user_id) search.set('user_id', params.user_id)
  for (const key of params.role_keys ?? []) search.append('role_keys', key)
  if (params.period) search.set('period', params.period)
  const serialized = search.toString()
  return apiRequest<EffectiveQuotaRead>(
    'admin',
    `/quota-policies/effective${serialized ? `?${serialized}` : ''}`,
    { token },
  )
}

// ---------------------------------------------------------------------------
// agent / prompt versions
// ---------------------------------------------------------------------------
export function listAgents(
  token: string,
  params: { limit?: number; offset?: number; name?: string; status?: string } = {},
): Promise<AgentConfigList> {
  return apiRequest<AgentConfigList>('admin', `/agents${query(params)}`, { token })
}

export function publishAgent(token: string, agentId: string): Promise<AgentConfigRead> {
  return apiRequest<AgentConfigRead>('admin', `/agents/${agentId}/publish`, {
    method: 'POST',
    token,
  })
}

export function listPrompts(
  token: string,
  params: { limit?: number; offset?: number; code?: string; status?: string } = {},
): Promise<PromptTemplateList> {
  return apiRequest<PromptTemplateList>('admin', `/prompt-templates${query(params)}`, { token })
}

export function publishPrompt(token: string, promptId: string): Promise<PromptTemplateRead> {
  return apiRequest<PromptTemplateRead>('admin', `/prompt-templates/${promptId}/publish`, {
    method: 'POST',
    token,
  })
}
