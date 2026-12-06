<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessageBox, ElNotification } from 'element-plus'
import { ApiError, request } from './api'

/*
 * The Runtime API is allowed to grow richer over time. Everything below is
 * defensive: unknown/absent fields become "未提供" instead of throwing, and
 * only whitelisted metadata is ever rendered. Raw messages, tool arguments,
 * provider keys, reasoning and arbitrary error text never enter the view model.
 */

type Dict = Record<string, unknown>

interface TraceEvent {
  type: string
  tool?: string
  callId?: string
  count?: number
  durationMs?: number
  error?: string
}
interface RunView {
  id?: string
  status?: string
  stopReason?: string
  configuredRuntime?: string
  executedRuntime?: string
  fallback: boolean
  modelCalls?: number
  toolCalls?: number
  inputTokens?: number
  outputTokens?: number
  trustedCostMicros?: number
  elapsedMs?: number
  error?: string
  events: TraceEvent[]
}
interface RunMetrics {
  modelCalls?: number
  toolCalls?: number
  inputTokens?: number
  outputTokens?: number
  trustedCostMicros?: number
  elapsedMs?: number
  fromRecent: boolean
  sample: number
  available: boolean
}
interface WorkerView {
  available?: boolean
  running?: boolean
  health?: string
  pid?: number
  restarts?: number
  lastError?: string
}
interface ServiceView {
  key: string
  label: string
  configured?: string
  effective?: string
  fallback: boolean
  fallbackReason?: string
  legacyAvailable?: boolean
  sdkVersion?: string
  worker: WorkerView
  activeRuns?: number
  maxConcurrent?: number
  metrics: RunMetrics
  runs: RunView[]
}
interface RuntimeView {
  configured?: string
  effective?: string
  fallback: boolean
  fallbackReason?: string
  legacyAvailable?: boolean
  sdkVersion?: string
  services: ServiceView[]
}

const SERVICE_LABELS: Record<string, string> = {
  qq: 'QQ', ilink: '微信 iLink', wechat: '微信', runtime: '全局 Runtime',
}
const STATUS_LABELS: Record<string, string> = {
  ok: '成功', success: '成功', completed: '完成', done: '完成', finished: '完成',
  timeout: '超时', cancelled: '已取消', canceled: '已取消', aborted: '已取消',
  error: '失败', failed: '失败', failure: '失败', running: '运行中',
  started: '运行中', fallback: '已回退', limited: '触发上限', partial: '部分完成',
}
const STOP_LABELS: Record<string, string> = {
  end_turn: '正常结束', stop: '正常结束', completed: '正常结束', done: '正常结束',
  max_tokens: '达到 Token 上限', length: '达到长度上限', tool_calls: '继续工具调用',
  timeout: '超时', cancelled: '已取消', canceled: '已取消', error: '错误',
  model_calls_limit: '模型调用上限', tool_calls_limit: '工具调用上限',
}
const EVENT_LABELS: Record<string, string> = {
  agent_start: '运行开始', agent_end: '运行结束', turn_start: '轮次开始', turn_end: '轮次结束',
  tool_execution_start: '工具开始', tool_execution_end: '工具结束', error: '错误',
  model_start: '模型开始', model_end: '模型结束', tool_result: '工具结果', event: '事件',
}
const ERROR_LABELS: Record<string, string> = {
  timeout: '超时', model_unavailable: '模型不可用', tool_failed: '工具失败',
  model_calls_limit: '模型调用上限', tool_calls_limit: '工具调用上限',
  invalid_tool: '非法工具', privacy_or_permission: '权限或隐私限制',
  public_query_required: '需要公开查询', bridge_error: 'Worker 通信错误',
  worker_exit: 'Worker 退出', worker_unavailable: 'Worker 不可用',
  cancelled: '已取消', error: '错误',
}
const HEALTH_LABELS: Record<string, string> = {
  healthy: '正常', ok: '正常', up: '正常', ready: '正常', running: '运行中',
  starting: '启动中', degraded: '降级', unhealthy: '异常', error: '异常',
  failed: '异常', down: '不可用', stopped: '已停止', unavailable: '不可用', unknown: '未知',
}
const OK_STATUS = new Set(['ok', 'success', 'completed', 'done', 'finished'])
const WARN_STATUS = new Set(['timeout', 'cancelled', 'canceled', 'aborted', 'limited', 'fallback', 'partial'])
const BAD_STATUS = new Set(['error', 'failed', 'failure'])

const state = ref<unknown>()
const busy = ref(false)
const loading = ref(false)
const error = ref('')
const refreshedAt = ref(0)
const emit = defineEmits<{ unauthorized: [] }>()

const isRecord = (value: unknown): value is Dict =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const asArray = (value: unknown): unknown[] => Array.isArray(value) ? value : []
const asText = (value: unknown): string | undefined =>
  typeof value === 'string' && value.trim() ? value.trim() : undefined
const asNumber = (value: unknown): number | undefined => {
  if (typeof value === 'number') return Number.isFinite(value) ? value : undefined
  if (typeof value !== 'string' || !value.trim()) return undefined
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : undefined
}
const asBool = (value: unknown): boolean | undefined => {
  if (typeof value === 'boolean') return value
  if (value === 'true') return true
  if (value === 'false') return false
  return undefined
}
const pick = (source: unknown, keys: readonly string[]): unknown => {
  if (!isRecord(source)) return undefined
  for (const key of keys) {
    const value = source[key]
    if (value !== undefined && value !== null) return value
  }
  return undefined
}
const recordAt = (source: unknown, keys: readonly string[]): Dict | undefined => {
  const value = pick(source, keys)
  return isRecord(value) ? value : undefined
}
const safeIdentifier = (value: unknown): string | undefined => {
  const text = asText(value)
  if (!text || text.length > 80) return undefined
  return /^[A-Za-z0-9][A-Za-z0-9_.:@-]*$/.test(text) ? text : undefined
}
// Categories/reasons are identifiers only: no spaces, punctuation or free text.
const safeCategory = (value: unknown): string | undefined => {
  const text = asText(value)
  return text && /^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(text) ? text : undefined
}
const safeVersion = (value: unknown): string | undefined => {
  const text = asText(value)
  return text && /^[A-Za-z0-9@][A-Za-z0-9@._/+-]{0,79}$/.test(text) ? text : undefined
}
const asRuntime = (value: unknown): string | undefined => {
  const id = safeIdentifier(value)?.toLowerCase()
  return id === 'pi' || id === 'legacy' ? id : undefined
}
const numberFrom = (sources: unknown[], keys: readonly string[]): number | undefined => {
  for (const source of sources) {
    const value = asNumber(pick(source, keys))
    if (value !== undefined) return value
  }
  return undefined
}
const firstArray = (candidates: unknown[][]): unknown[] =>
  candidates.find(candidate => candidate.length > 0) ?? []

const runtimeLabel = (id?: string) =>
  id === 'pi' ? 'Pi Agent Core' : id === 'legacy' ? 'Legacy Runtime' : '未提供'
const runtimeShort = (id?: string) => id === 'pi' ? 'Pi' : id === 'legacy' ? 'Legacy' : '—'
const statusLabel = (status?: string) => status ? (STATUS_LABELS[status] ?? status) : '—'
const stopLabel = (reason?: string) => reason ? (STOP_LABELS[reason] ?? reason) : '—'
const eventLabel = (type: string) => EVENT_LABELS[type] ?? type
const errorLabel = (category?: string) => category ? (ERROR_LABELS[category] ?? category) : '—'
const boolText = (value?: boolean) => value === true ? '是' : value === false ? '否' : '未提供'
const countText = (value?: number) =>
  value === undefined ? '—' : new Intl.NumberFormat('zh-CN').format(value)
const money = (micros: number) => '$' + (micros / 1_000_000).toFixed(4)
const trustedCostText = (micros?: number) => micros === undefined ? '未提供' : money(micros)
const costText = (micros?: number) => micros === undefined ? '—' : money(micros)
const durationText = (ms?: number): string => {
  if (ms === undefined) return '—'
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)} s`
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`
}
const statusTone = (status?: string) => {
  if (!status) return 'idle'
  if (OK_STATUS.has(status)) return 'ok'
  if (WARN_STATUS.has(status)) return 'warn'
  if (BAD_STATUS.has(status)) return 'bad'
  return 'idle'
}

function healthOf(source: unknown): string | undefined {
  const value = pick(source, ['health', 'worker_health', 'workerHealth'])
  if (typeof value === 'string') return safeCategory(value)
  if (isRecord(value)) return safeCategory(pick(value, ['state', 'status', 'health']))
  const fallback = pick(source, ['state', 'status'])
  return typeof fallback === 'string' ? safeCategory(fallback) : undefined
}

function runtimeFields(source: unknown): {
  configured?: string; effective?: string; fallback?: boolean; reason?: string
} {
  if (!isRecord(source)) return {}
  const nested = recordAt(source, ['runtime', 'runtime_state', 'runtimeState'])
  return {
    configured: asRuntime(pick(source, ['configured_runtime', 'configuredRuntime', 'configured']))
      ?? asRuntime(pick(nested, ['configured_runtime', 'configuredRuntime', 'configured', 'requested'])),
    effective: asRuntime(pick(source, ['effective_runtime', 'effectiveRuntime', 'effective', 'active', 'runtime_mode', 'runtimeMode']))
      ?? asRuntime(pick(nested, ['effective_runtime', 'effectiveRuntime', 'effective', 'active']))
      ?? asRuntime(pick(source, ['runtime'])),
    fallback: asBool(pick(source, ['fallback', 'fallback_active', 'fallbackActive', 'fell_back', 'fellBack', 'degraded', 'is_fallback']))
      ?? asBool(pick(nested, ['fallback', 'fallback_active', 'fell_back', 'degraded'])),
    reason: safeCategory(pick(source, ['fallback_reason', 'fallbackReason', 'degraded_reason', 'reason']))
      ?? safeCategory(pick(nested, ['fallback_reason', 'fallbackReason', 'reason'])),
  }
}

function workerOf(sources: unknown[]): WorkerView {
  const worker: WorkerView = {}
  for (const source of sources) {
    if (!isRecord(source)) continue
    const nested = recordAt(source, ['worker'])
    for (const candidate of [source, nested]) {
      if (!candidate) continue
      worker.available ??= asBool(pick(candidate, ['available', 'sdk_available', 'sdkAvailable']))
      worker.running ??= asBool(pick(candidate, ['running', 'worker_running', 'workerRunning']))
      worker.pid ??= asNumber(pick(candidate, ['pid', 'worker_pid', 'workerPid']))
      worker.restarts ??= asNumber(pick(candidate, ['restarts', 'restart_count', 'restartCount']))
      worker.health ??= healthOf(candidate)
      worker.lastError ??= safeCategory(pick(candidate, ['last_error', 'lastError', 'last_error_category', 'lastErrorCategory']))
        ?? safeCategory(pick(recordAt(candidate, ['error']), ['category', 'kind', 'type']))
    }
  }
  return worker
}

function trustedCostFrom(sources: unknown[]): number | undefined {
  for (const source of sources) {
    if (!isRecord(source)) continue
    const named = asNumber(pick(source, ['trusted_cost_micros', 'trustedCostMicros', 'trusted_micros', 'trustedMicros']))
    if (named !== undefined) return named
    for (const key of ['cost', 'estimate', 'cost_estimate', 'costEstimate', 'usage_cost', 'usageCost']) {
      const estimate = recordAt(source, [key])
      if (!estimate) continue
      const micros = asNumber(pick(estimate, ['micros', 'estimated_micros', 'estimatedMicros', 'cost_micros', 'costMicros', 'amount_micros', 'amountMicros']))
      if (micros !== undefined && asBool(pick(estimate, ['trusted', 'verified', 'is_trusted', 'isTrusted'])) === true) {
        return micros
      }
    }
    const micros = asNumber(pick(source, ['cost_micros', 'costMicros', 'estimated_micros', 'estimatedMicros']))
    const trusted = asBool(pick(source, ['cost_trusted', 'costTrusted', 'trusted_cost', 'trustedCost', 'pricing_trusted']))
    if (micros !== undefined && trusted === true) return micros
  }
  return undefined
}

function normalizeEvent(raw: unknown): TraceEvent {
  const record = isRecord(raw) ? raw : {}
  const isError = asBool(pick(record, ['isError', 'is_error']))
  return {
    type: safeCategory(pick(record, ['type', 'event', 'kind']))
      ?? (typeof raw === 'string' ? safeCategory(raw) : undefined)
      ?? 'event',
    tool: safeCategory(pick(record, ['toolName', 'tool_name', 'tool'])),
    callId: safeIdentifier(pick(record, ['toolCallId', 'tool_call_id', 'callId', 'call_id']))?.slice(0, 48),
    count: asNumber(pick(record, ['count', 'calls', 'call_count', 'callCount', 'result_count', 'resultCount'])),
    durationMs: asNumber(pick(record, ['duration_ms', 'durationMs', 'elapsed_ms', 'elapsedMs', 'duration'])),
    error: safeCategory(pick(record, ['error_category', 'errorCategory', 'error_kind', 'errorKind', 'error_type', 'errorType', 'error']))
      ?? (isError === true ? 'error' : undefined),
  }
}

function normalizeRun(raw: unknown): RunView {
  const record = isRecord(raw) ? raw : {}
  const usage = recordAt(record, ['usage', 'tokens', 'token_usage', 'tokenUsage'])
  return {
    id: safeIdentifier(pick(record, ['run_id', 'runId', 'id']))?.slice(0, 48),
    status: safeCategory(pick(record, ['status', 'outcome', 'state'])),
    stopReason: safeCategory(pick(record, ['stop_reason', 'stopReason', 'finish_reason', 'finishReason'])),
    configuredRuntime: asRuntime(pick(record, ['configured_runtime', 'configuredRuntime'])),
    executedRuntime: asRuntime(pick(record, ['executed_runtime', 'executedRuntime'])),
    fallback: asBool(pick(record, ['fallback', 'fallback_active', 'fallbackActive', 'fell_back', 'degraded'])) === true,
    modelCalls: asNumber(pick(record, ['model_calls', 'modelCalls'])),
    toolCalls: asNumber(pick(record, ['tool_calls', 'toolCalls'])),
    inputTokens: asNumber(pick(record, ['input_tokens', 'inputTokens', 'prompt_tokens', 'promptTokens']))
      ?? asNumber(pick(usage, ['input', 'input_tokens', 'inputTokens', 'prompt'])),
    outputTokens: asNumber(pick(record, ['output_tokens', 'outputTokens', 'completion_tokens', 'completionTokens']))
      ?? asNumber(pick(usage, ['output', 'output_tokens', 'outputTokens', 'completion'])),
    trustedCostMicros: trustedCostFrom([record, usage]),
    elapsedMs: asNumber(pick(record, ['elapsed_ms', 'elapsedMs', 'duration_ms', 'durationMs', 'total_elapsed_ms', 'totalElapsedMs'])),
    error: safeCategory(pick(record, ['error_category', 'errorCategory', 'error_kind', 'errorKind', 'error_type', 'errorType', 'error'])),
    events: asArray(pick(record, ['events', 'event_trace', 'eventTrace', 'trace']))
      .slice(0, 128)
      .map(normalizeEvent),
  }
}

function normalizeService(key: string, raw: unknown, top?: RuntimeView): ServiceView {
  const item = isRecord(raw) ? raw : {}
  const pi = recordAt(item, ['pi'])
  const workerRecord = recordAt(item, ['worker'])
  const fields = runtimeFields(item)
  const configured = fields.configured ?? asRuntime(pick(pi, ['configured_runtime', 'configuredRuntime', 'configured'])) ?? top?.configured
  const effective = fields.effective
    ?? asRuntime(pick(pi, ['effective_runtime', 'effectiveRuntime', 'runtime_mode', 'runtimeMode']))
    ?? top?.effective
  const fallback = fields.fallback ?? (configured === 'pi' && effective === 'legacy')
  const runsRecord = recordAt(item, ['runs', 'run_stats', 'runStats'])
  const recent = firstArray([
    asArray(pick(item, ['recent', 'recent_runs', 'recentRuns'])),
    asArray(pick(pi, ['recent', 'recent_runs', 'recentRuns'])),
    asArray(pick(item, ['runs'])),
    asArray(pick(runsRecord, ['recent', 'items', 'runs'])),
  ]).slice(0, 20)
  const runs = recent.map(normalizeRun)

  const stats = recordAt(item, ['stats', 'totals', 'summary', 'metrics'])
  const piStats = recordAt(pi, ['stats', 'totals', 'summary', 'metrics'])
  const usage = recordAt(item, ['usage']) ?? recordAt(pi, ['usage'])
  const tokens = recordAt(item, ['tokens', 'token_usage', 'tokenUsage'])
    ?? recordAt(pi, ['tokens', 'token_usage', 'tokenUsage'])
  const sources: unknown[] = [stats, piStats, usage, tokens, runsRecord, item, pi]

  let fromRecent = false
  const sumRuns = (selector: (run: RunView) => number | undefined): number | undefined => {
    let total = 0
    let seen = false
    for (const run of runs) {
      const value = selector(run)
      if (value === undefined) continue
      total += value
      seen = true
    }
    return seen ? total : undefined
  }
  const metric = (direct: number | undefined, selector: (run: RunView) => number | undefined) => {
    if (direct !== undefined) return direct
    const summed = sumRuns(selector)
    if (summed !== undefined) fromRecent = true
    return summed
  }

  const modelCalls = metric(
    numberFrom(sources, ['model_calls', 'modelCalls', 'models']),
    run => run.modelCalls,
  )
  const toolCalls = metric(
    numberFrom(sources, ['tool_calls', 'toolCalls', 'tools']),
    run => run.toolCalls,
  )
  const inputTokens = metric(
    numberFrom(sources, ['input_tokens', 'inputTokens', 'prompt_tokens', 'promptTokens'])
      ?? numberFrom([tokens, usage, stats, piStats], ['input', 'prompt']),
    run => run.inputTokens,
  )
  const outputTokens = metric(
    numberFrom(sources, ['output_tokens', 'outputTokens', 'completion_tokens', 'completionTokens'])
      ?? numberFrom([tokens, usage, stats, piStats], ['output', 'completion']),
    run => run.outputTokens,
  )
  const trustedCostMicros = metric(
    trustedCostFrom(sources),
    run => run.trustedCostMicros,
  )
  const elapsedMs = metric(
    numberFrom(sources, ['total_elapsed_ms', 'totalElapsedMs', 'elapsed_ms', 'elapsedMs', 'duration_ms', 'durationMs']),
    run => run.elapsedMs,
  )
  const metrics: RunMetrics = {
    modelCalls, toolCalls, inputTokens, outputTokens, trustedCostMicros, elapsedMs,
    fromRecent,
    sample: runs.length,
    available: [modelCalls, toolCalls, inputTokens, outputTokens, trustedCostMicros, elapsedMs]
      .some(value => value !== undefined),
  }

  return {
    key,
    label: SERVICE_LABELS[key] ?? safeIdentifier(key) ?? 'Runtime',
    configured,
    effective,
    fallback,
    fallbackReason: fields.reason ?? safeCategory(pick(pi, ['fallback_reason', 'fallbackReason'])),
    legacyAvailable: asBool(pick(item, ['legacy_available', 'legacyAvailable'])) ?? asBool(pick(item, ['legacy'])) ?? top?.legacyAvailable,
    sdkVersion: safeVersion(pick(pi, ['sdk_version', 'sdkVersion', 'version', 'pi_version', 'piVersion']))
      ?? safeVersion(pick(workerRecord, ['sdk_version', 'sdkVersion', 'version']))
      ?? safeVersion(pick(item, ['sdk_version', 'sdkVersion', 'pi_sdk_version', 'piSdkVersion']))
      ?? top?.sdkVersion,
    worker: workerOf([pi, item]),
    activeRuns: asNumber(pick(item, ['active_runs', 'activeRuns', 'running_runs', 'runningRuns', 'active_run_count']))
      ?? asNumber(pick(runsRecord, ['active', 'active_runs', 'activeRuns', 'running', 'running_runs']))
      ?? asNumber(pick(pi, ['active_runs', 'activeRuns', 'running_runs', 'runningRuns'])),
    maxConcurrent: asNumber(pick(item, ['max_concurrent', 'maxConcurrent', 'max_concurrent_runs', 'maxConcurrentRuns', 'concurrency', 'max_parallel', 'maxParallel']))
      ?? asNumber(pick(runsRecord, ['max_concurrent', 'maxConcurrent', 'limit', 'capacity']))
      ?? asNumber(pick(pi, ['max_concurrent', 'maxConcurrent', 'max_concurrent_runs', 'maxConcurrentRuns', 'concurrency'])),
    metrics,
    runs,
  }
}

function normalizeState(raw: unknown): RuntimeView {
  const record = isRecord(raw) ? raw : {}
  const topPi = recordAt(record, ['pi'])
  const fields = runtimeFields(record)
  const top: RuntimeView = {
    configured: fields.configured ?? asRuntime(pick(topPi, ['configured_runtime', 'configuredRuntime', 'configured'])),
    effective: fields.effective ?? asRuntime(pick(topPi, ['effective_runtime', 'effectiveRuntime', 'runtime_mode', 'runtimeMode'])),
    fallback: fields.fallback === true,
    fallbackReason: fields.reason,
    legacyAvailable: asBool(pick(record, ['legacy_available', 'legacyAvailable'])) ?? asBool(pick(record, ['legacy'])),
    sdkVersion: safeVersion(pick(topPi, ['sdk_version', 'sdkVersion', 'version', 'pi_version', 'piVersion']))
      ?? safeVersion(pick(record, ['sdk_version', 'sdkVersion', 'pi_sdk_version', 'piSdkVersion'])),
    services: [],
  }

  const rawServices = pick(record, ['services'])
  const entries: [string, unknown][] = isRecord(rawServices)
    ? Object.entries(rawServices)
    : asArray(rawServices).map((item, index) => [
      safeIdentifier(pick(item, ['name', 'channel', 'key'])) ?? `service-${index + 1}`,
      item,
    ])
  const services = entries.length
    ? entries.map(([key, item]) => normalizeService(key, item, top))
    : [normalizeService('runtime', record, top)]

  const configured = [...new Set(services.map(service => service.configured).filter((id): id is string => Boolean(id)))]
  const effective = [...new Set(services.map(service => service.effective).filter((id): id is string => Boolean(id)))]
  return {
    configured: top.configured ?? (configured.length === 1 ? configured[0] : undefined),
    effective: top.effective ?? (effective.length === 1 ? effective[0] : undefined),
    fallback: top.fallback || services.some(service => service.fallback),
    fallbackReason: top.fallbackReason ?? services.find(service => service.fallbackReason)?.fallbackReason,
    legacyAvailable: top.legacyAvailable ?? (services.length ? services.every(service => service.legacyAvailable !== false) : undefined),
    sdkVersion: top.sdkVersion,
    services,
  }
}

const view = computed<RuntimeView | undefined>(() =>
  state.value === undefined ? undefined : normalizeState(state.value))
const refreshedLabel = computed(() => refreshedAt.value
  ? new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit',
  }).format(new Date(refreshedAt.value))
  : '')
const piUnavailable = computed(() => {
  const services = view.value?.services ?? []
  return services.length === 0 || services.some(service => service.worker.available === false)
})
const legacyUnavailable = computed(() => {
  const current = view.value
  if (!current) return true
  if (current.legacyAvailable === false) return true
  return current.services.some(service => service.legacyAvailable === false)
})

function workerHealth(service: ServiceView): string {
  const health = service.worker.health
  if (health) return HEALTH_LABELS[health.toLowerCase()] ?? health
  if (service.worker.available === false) return '不可用'
  if (service.worker.running === true) return '运行中'
  if (service.worker.running === false) return '未运行'
  return '未提供'
}

function unauthorized() {
  state.value = undefined
  error.value = ''
  emit('unauthorized')
}

let requestSequence = 0
async function load() {
  const ticket = ++requestSequence
  loading.value = true
  try {
    const next = await request<unknown>('runtime')
    if (ticket !== requestSequence) return
    state.value = next
    error.value = ''
    refreshedAt.value = Date.now()
  } catch (caught) {
    if (ticket !== requestSequence) return
    if (caught instanceof ApiError && caught.status === 401) {
      unauthorized()
      return
    }
    error.value = caught instanceof Error ? caught.message : 'Runtime 状态暂不可用'
  } finally {
    if (ticket === requestSequence) loading.value = false
  }
}

async function apply(target: 'legacy' | 'pi') {
  if (!view.value) return
  try {
    await ElMessageBox.confirm(
      target === 'pi'
        ? '确认将全部渠道切换到 Pi Runtime？仅在 Worker 可用时生效。'
        : '确认将全部渠道回退到 Legacy Runtime？普通聊天仍由人格引擎完成。',
      target === 'pi' ? '切换 Runtime' : '回退 Runtime',
      {
        confirmButtonText: target === 'pi' ? '确认切换' : '确认回退',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return // The author closed the confirmation; issue no request.
  }
  busy.value = true
  error.value = ''
  try {
    const body = { action: 'runtime_switch', runtime: target }
    const token = await request<{ confirmation: string }>('confirmation', body)
    await request('operations', { ...body, confirmation: token.confirmation })
    ElNotification.success(target === 'pi' ? '已切换到 Pi Runtime' : '已回退到 Legacy Runtime')
    await load()
  } catch (caught) {
    if (caught instanceof ApiError && caught.status === 401) {
      unauthorized()
      return
    }
    error.value = caught instanceof Error ? caught.message : 'Runtime 切换失败'
    ElNotification.error(error.value)
  } finally {
    busy.value = false
  }
}

onMounted(() => { void load() })
</script>

<template>
  <section class="runtime-panel" v-loading="loading">
    <div class="sheet runtime-head">
      <div class="runtime-head-main">
        <small>Agent Runtime</small>
        <h2>{{ runtimeLabel(view?.effective) }}</h2>
        <p>普通闲聊不进入 Agent；需要工具时由 Runtime 规划，最终回复仍由人格引擎完成。</p>
        <div v-if="view" class="runtime-pairs runtime-pairs-inline">
          <span>配置 Runtime <strong data-testid="configured-runtime">{{ runtimeLabel(view.configured) }}</strong></span>
          <span>生效 Runtime <strong data-testid="effective-runtime">{{ runtimeLabel(view.effective) }}</strong></span>
          <span v-if="view.fallback" class="runtime-tag warn" data-testid="global-fallback">已回退</span>
        </div>
      </div>
      <div class="runtime-actions">
        <small v-if="refreshedLabel" class="runtime-refreshed">最后刷新 {{ refreshedLabel }}</small>
        <el-button size="small" data-testid="runtime-refresh" :loading="loading" @click="load">刷新 Runtime</el-button>
        <el-button size="small" :disabled="busy || !view || view.effective === 'legacy' || legacyUnavailable" @click="apply('legacy')">回退 Legacy</el-button>
        <el-button size="small" type="primary" :disabled="busy || !view || view.effective === 'pi' || piUnavailable" @click="apply('pi')">切换到 Pi</el-button>
      </div>
    </div>

    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <p v-if="!view && !error" class="sheet runtime-loading">正在读取 Runtime 状态…</p>

    <div v-if="view" class="runtime-grid">
      <article v-for="service in view.services" :key="service.key" class="sheet runtime-card" :data-testid="'runtime-service-' + service.key">
        <div class="runtime-card-head">
          <h3>{{ service.label }}</h3>
          <span class="runtime-tag" :class="service.effective === 'pi' ? 'pi' : 'legacy'">{{ runtimeShort(service.effective) }}</span>
        </div>
        <div class="runtime-pairs">
          <span>配置 <strong>{{ runtimeLabel(service.configured) }}</strong></span>
          <span>生效 <strong>{{ runtimeLabel(service.effective) }}</strong></span>
        </div>
        <p v-if="service.fallback" class="runtime-fallback" :data-testid="'runtime-fallback-' + service.key">
          <span class="runtime-tag warn">已回退</span>
          <span v-if="service.fallbackReason">原因：{{ errorLabel(service.fallbackReason) }}</span>
          <span v-else>配置为 {{ runtimeShort(service.configured) }}，当前由 {{ runtimeShort(service.effective) }} 生效</span>
        </p>
        <p v-else-if="service.configured && service.effective && service.configured !== service.effective" class="runtime-fallback">
          <span class="runtime-tag warn">配置未生效</span>
        </p>

        <dl class="runtime-facts">
          <div><dt>SDK 版本</dt><dd>{{ service.sdkVersion || '未提供' }}</dd></div>
          <div><dt>Worker 健康</dt><dd>{{ workerHealth(service) }}</dd></div>
          <div><dt>SDK 可用</dt><dd>{{ boolText(service.worker.available) }}</dd></div>
          <div><dt>Worker PID</dt><dd>{{ service.worker.pid ?? '—' }}</dd></div>
          <div><dt>重启次数</dt><dd>{{ countText(service.worker.restarts) }}</dd></div>
          <div><dt>活跃 / 上限</dt><dd>{{ service.activeRuns ?? '—' }} / {{ service.maxConcurrent ?? '—' }}</dd></div>
        </dl>
        <p v-if="service.worker.lastError" class="runtime-note">最近错误类别：{{ errorLabel(service.worker.lastError) }}</p>

        <div class="runtime-stats">
          <div class="runtime-stat">
            <small>模型 / 工具调用</small>
            <strong>{{ countText(service.metrics.modelCalls) }} / {{ countText(service.metrics.toolCalls) }}</strong>
          </div>
          <div class="runtime-stat">
            <small>输入 / 输出 Token</small>
            <strong>{{ countText(service.metrics.inputTokens) }} / {{ countText(service.metrics.outputTokens) }}</strong>
          </div>
          <div class="runtime-stat">
            <small>受信费用估算</small>
            <strong>{{ trustedCostText(service.metrics.trustedCostMicros) }}</strong>
          </div>
          <div class="runtime-stat">
            <small>总耗时</small>
            <strong>{{ durationText(service.metrics.elapsedMs) }}</strong>
          </div>
        </div>
        <p v-if="service.metrics.available" class="runtime-note">
          统计口径：{{ service.metrics.fromRecent ? `最近 ${service.metrics.sample} 次运行汇总` : '后端返回的汇总值' }}；费用仅在服务端标记受信时展示。
        </p>
        <p v-else class="runtime-note">后端尚未提供汇总计数；展开最近运行可查看单次数据。</p>

        <div class="runtime-runs">
          <div class="runtime-runs-head">
            <h4>最近运行</h4>
            <small v-if="service.runs.length">最近 {{ service.runs.length }} 条 · 展开查看脱敏事件轨迹</small>
          </div>
          <div v-if="service.runs.length" class="runtime-run-list">
            <details v-for="(run, index) in service.runs" :key="run.id || index" class="runtime-run">
              <summary>
                <span class="runtime-tag" :class="statusTone(run.status)">{{ statusLabel(run.status) }}</span>
                <span class="runtime-run-title">{{ run.id || `运行 ${index + 1}` }}</span>
                <span v-if="run.fallback" class="runtime-tag warn">回退</span>
                <span v-if="run.executedRuntime" class="runtime-tag">{{ run.executedRuntime === 'pi' ? 'Pi' : 'Legacy' }}</span>
                <span v-if="run.error" class="runtime-tag bad">{{ errorLabel(run.error) }}</span>
                <span class="runtime-run-meta">
                  <span>停止 {{ stopLabel(run.stopReason) }}</span>
                  <span>模型/工具 {{ countText(run.modelCalls) }} / {{ countText(run.toolCalls) }}</span>
                  <span>Token {{ countText(run.inputTokens) }} / {{ countText(run.outputTokens) }}</span>
                  <span>费用 {{ costText(run.trustedCostMicros) }}</span>
                  <span>耗时 {{ durationText(run.elapsedMs) }}</span>
                </span>
              </summary>
              <div class="trace" data-testid="event-trace">
                <p v-if="!run.events.length" class="runtime-note">本次运行没有可展示的事件。</p>
                <ul v-else class="trace-list">
                  <li v-for="(event, eventIndex) in run.events" :key="eventIndex">
                    <span class="trace-type">{{ eventLabel(event.type) }}</span>
                    <span v-if="event.tool">工具 {{ event.tool }}</span>
                    <span v-if="event.callId">调用 ID {{ event.callId }}</span>
                    <span v-if="event.count !== undefined">次数 {{ event.count }}</span>
                    <span v-if="event.durationMs !== undefined">耗时 {{ durationText(event.durationMs) }}</span>
                    <span v-if="event.error" class="trace-error">错误 {{ errorLabel(event.error) }}</span>
                  </li>
                </ul>
                <p class="trace-note">仅展示事件类型、工具名/调用 ID、次数、耗时与错误类别；不展示消息正文、工具参数、密钥或推理。</p>
              </div>
            </details>
          </div>
          <p v-else class="runtime-empty">暂无运行记录。</p>
        </div>
      </article>
    </div>
  </section>
</template>
