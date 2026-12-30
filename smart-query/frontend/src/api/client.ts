/** Typed fetch wrapper for the two independent services. */

export type Service = 'admin' | 'query'

export interface FieldError {
  field: string
  message: string
  type: string
}

/** Identical error envelope on admin-svc and query-svc. */
export interface ApiErrorPayload {
  error: {
    code: string
    message: string
    trace_id: string
    details: Record<string, unknown>
  }
}

export class ApiError extends Error {
  readonly code: string
  readonly status: number
  readonly traceId: string
  readonly details: Record<string, unknown>

  constructor(
    code: string,
    message: string,
    status: number,
    details: Record<string, unknown> = {},
    traceId = '',
  ) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.details = details
    this.traceId = traceId
  }

  /** 422 responses carry structured field errors under `details.field_errors`. */
  get fieldErrors(): FieldError[] {
    const raw = this.details.field_errors
    return Array.isArray(raw) ? (raw as FieldError[]) : []
  }
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  /** Multipart body; mutually exclusive with `body` and sets no Content-Type. */
  formData?: FormData
  token?: string | null
  signal?: AbortSignal
  /** Request deadline; defaults to 20s so a hung backend shows a retry hint. */
  timeoutMs?: number
}

const BASE_URLS: Record<Service, string> = {
  admin: import.meta.env.VITE_ADMIN_API_BASE || '/api/v1/admin',
  query: import.meta.env.VITE_QUERY_API_BASE || '/api/v1/query',
}

const DEFAULT_TIMEOUT_MS = 20_000

export function serviceUrl(service: Service, path: string): string {
  const normalized = path.startsWith('/') ? path : `/${path}`
  return `${BASE_URLS[service]}${normalized}`
}

function isApiErrorPayload(value: unknown): value is ApiErrorPayload {
  if (typeof value !== 'object' || value === null || !('error' in value)) {
    return false
  }
  const error = (value as { error: unknown }).error
  return (
    typeof error === 'object' &&
    error !== null &&
    'code' in error &&
    'message' in error &&
    'trace_id' in error
  )
}

function parseJson(text: string): unknown {
  if (!text) return null
  try {
    return JSON.parse(text)
  } catch {
    // A proxy/HTML error page is not the contract envelope; keep the status.
    return null
  }
}

export async function apiRequest<T>(
  service: Service,
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const headers: Record<string, string> = { Accept: 'application/json' }
  let body: BodyInit | undefined
  if (options.formData !== undefined) {
    body = options.formData
  } else if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(options.body)
  }
  if (options.token) {
    headers.Authorization = `Bearer ${options.token}`
  }

  const controller = new AbortController()
  let timedOut = false
  const timer = setTimeout(() => {
    timedOut = true
    controller.abort()
  }, options.timeoutMs ?? DEFAULT_TIMEOUT_MS)
  const forwardAbort = (): void => controller.abort()
  if (options.signal) {
    if (options.signal.aborted) controller.abort()
    else options.signal.addEventListener('abort', forwardAbort, { once: true })
  }

  let response: Response
  try {
    response = await fetch(serviceUrl(service, path), {
      method: options.method ?? 'GET',
      headers,
      body,
      signal: controller.signal,
    })
  } catch (cause) {
    if (options.signal?.aborted) throw cause
    throw new ApiError(
      'SMQ-CLIENT-NETWORK',
      timedOut ? '请求超时，请重试' : '网络不可用，请检查连接后重试',
      0,
      { reason: timedOut ? 'timeout' : 'network' },
    )
  } finally {
    clearTimeout(timer)
    options.signal?.removeEventListener('abort', forwardAbort)
  }

  const payload = parseJson(await response.text())

  if (!response.ok) {
    if (isApiErrorPayload(payload)) {
      throw new ApiError(
        payload.error.code,
        payload.error.message,
        response.status,
        payload.error.details,
        payload.error.trace_id,
      )
    }
    throw new ApiError('SMQ-COMMON-500', `HTTP ${response.status}`, response.status)
  }

  return payload as T
}
