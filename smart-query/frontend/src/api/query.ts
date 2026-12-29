/** query-svc REST calls; request/response shapes come from the generated OpenAPI types. */

import type { components } from '@/api/generated/query'

import { apiRequest } from './client'

export type SessionCreateResult = components['schemas']['SessionCreateResult']
export type SessionRead = components['schemas']['SessionRead']
export type TurnRead = components['schemas']['TurnRead']
export type TurnList = components['schemas']['TurnList']
export type TurnCreate = components['schemas']['TurnCreate']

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

export { apiRequest }
