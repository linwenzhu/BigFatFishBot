export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}

let csrf = ''
export async function request<T>(path: string, body?: object): Promise<T> {
  const response = await fetch('/v2/admin/' + path, {
    credentials: 'same-origin',
    cache: 'no-store',
    redirect: 'error',
    headers: body ? { 'content-type': 'application/json', 'x-csrf-token': csrf } : {},
    method: body ? 'POST' : 'GET',
    body: body ? JSON.stringify(body) : undefined,
  })
  const result = await response.json() as T & { detail?: string; csrf?: string }
  if (!response.ok) throw new ApiError(response.status, result.detail || '服务暂时不可用')
  if (result.csrf) csrf = result.csrf
  return result
}

export interface Overview {
  ready: boolean
  database: number
  model_latency: { p50: number | null; p95: number | null; samples: number }
  users: number
  approved: number
  channels: Record<string, { online: boolean; last: number | null }>
  tasks: [string, string, number][]
  model: { requests: number; tokens: number; micros: number }
  network: { requests: number; micros: number }
  counts: { memory_items: number; quality_feedback: number; archive_retry: number }
}
export interface User {
  id: string; state: string; consent: boolean; channel: string; admin: boolean; grants: string[]
}
export interface Persona {
  id: string; name: string; version: number; visibility: string; enabled: boolean; granted: number
}
export interface Task {
  id: string; channel: string; user: string; batch: string | null
  phase: string; created: number; receipts: string[]; attempts: number
}
export interface Event { action: string; target: string; ok: boolean; created: number }

export interface Usage {
  days: number; requests: number; tokens: number; micros: number; network_requests: number; network_micros: number
  recorded_tokens: { input: number; output: number }
  users: { id: string; channel: string; requests: number; tokens: number; model_micros: number; web_micros: number }[]
  channels: { channel: string; model_micros: number; web_micros: number }[]
}
