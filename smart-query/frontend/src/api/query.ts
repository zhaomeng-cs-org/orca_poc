/** query-svc REST calls; request/response shapes come from the generated OpenAPI types. */

import type { components } from '@/api/generated/query'

import { apiRequest } from './client'

export type SessionCreateResult = components['schemas']['SessionCreateResult']
export type SessionRead = components['schemas']['SessionRead']
export type TurnRead = components['schemas']['TurnRead']
export type TurnList = components['schemas']['TurnList']
export type TurnCreate = components['schemas']['TurnCreate']
export type ExportCreate = components['schemas']['ExportCreate']
export type ExportLaunch = components['schemas']['ExportLaunch']

export async function createSession(
  token: string,
  signal?: AbortSignal,
): Promise<SessionCreateResult> {
  return apiRequest<SessionCreateResult>('query', '/sessions', {
    method: 'POST',
    token,
    signal,
  })
}

export async function getSession(
  token: string,
  sessionId: string,
  signal?: AbortSignal,
): Promise<SessionRead> {
  return apiRequest<SessionRead>('query', `/sessions/${sessionId}`, { token, signal })
}

export async function listTurns(
  token: string,
  sessionId: string,
  signal?: AbortSignal,
): Promise<TurnList> {
  return apiRequest<TurnList>('query', `/sessions/${sessionId}/turns`, { token, signal })
}

/** Export a finished turn. Only `turn_id` is sent; the server resolves the SQL. */
export async function createExport(
  token: string,
  body: ExportCreate,
  signal?: AbortSignal,
): Promise<ExportLaunch> {
  return apiRequest<ExportLaunch>('query', '/exports', {
    method: 'POST',
    token,
    signal,
    body,
  })
}

export { apiRequest }
