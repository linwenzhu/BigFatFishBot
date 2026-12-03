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

export async function download(path: string, body: object, name: string): Promise<void> {
  const response = await fetch('/v2/admin/' + path, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store', redirect: 'error',
    headers: { 'content-type': 'application/json', 'x-csrf-token': csrf },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    const message = await response.json() as { detail?: string }
    throw new ApiError(response.status, message.detail || '下载失败')
  }
  const url = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export interface Overview {
  ready: boolean
  release?: string
  scope?: string
  global_model_limits?: number[]
  database: number
  model_latency: { p50: number | null; p95: number | null; samples: number }
  users: number
  approved: number
  channels: Record<string, ChannelStatus>
  tasks: [string, string, number][]
  model: { requests: number; tokens: number; micros: number }
  network: { requests: number; micros: number }
  counts: { memory_items: number; quality_feedback: number; archive_retry: number }
}
export interface ChannelStatus {
  online: boolean; last: number | null; heartbeat?: number | null; accounts?: number; bindings?: number | null
  error?: string; version?: string | null; can_restart?: boolean
  users?: number; today?: number; backlog?: number; error_rate?: number
  model?: { requests: number; tokens: number; micros: number }; model_limits?: number[]
}
export interface User {
  id: string; state: string; consent: boolean; channel: string; admin: boolean; grants: string[]; engine_pilots?: string[]
}
export interface EngineProfile {
  engine: string; pilot_only: boolean; temperature: number | null; top_p: number | null;
  max_tokens: number | null; prompt: string; world_info: boolean; dynamic_examples: boolean
}
export interface ReplyDelivery {
  layout: 'single' | 'natural' | 'sentence'; max_bubbles: number;
  delay_min: number; delay_max: number; length: 'adaptive' | 'brief' | 'detailed'
}
export interface EngineStatus {
  requested: string; effective: string; available: string[]
  version: { engine: string; persona: number; runtime: string; model?: string; skill?: string } | null
  health?: { state: string; usable: boolean; compile_failures: number; probe_failures: number; last_stage: string } | null
  profile: EngineProfile | null; errors: Record<string, number>
}
export interface Persona {
  id: string; name: string; version: number; visibility: string; enabled: boolean; granted: number; conversation_engine: EngineStatus; engine_pilots: number
  skill_version?: string | null; model_configured?: string; reply_delivery: ReplyDelivery
}
export interface Task {
  id: string; channel: string; user: string; batch: string | null
  phase: string; created: number; receipts: string[]; attempts: number
}
export interface Event { action: string; target: string; ok: boolean; created: number; channel?: string | null }

export interface Usage {
  days: number; requests: number; tokens: number; micros: number; network_requests: number; network_micros: number
  recorded_tokens: { input: number; output: number }
  users: { id: string; channel: string; requests: number; tokens: number; model_micros: number; web_micros: number }[]
  channels: { channel: string; model_micros: number; web_micros: number; billed_micros?: number | null;
    settled_estimated_micros?: number; reserved_micros?: number; historical_unclassified_micros?: number }[]
  personas?: { channel: string; persona: string; requests: number; input: number; output: number;
    estimated_micros: number; reserved_micros: number }[]
}
