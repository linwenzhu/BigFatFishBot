<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { request } from './api'

type Channel = 'qq' | 'ilink'
interface Config {
  enabled: boolean; capture_enabled: boolean; auto_enabled: boolean; delivery_hours: number
  currency: 'USD' | 'CNY'; profile: string; timezone: string; at: string; retention_hours: number
  article_days: number; catchup_hours: number; history: number; part_bytes: number
  delivery: boolean; channels: Channel[]; per_article: number; per_user: number
  daily_budget: number; daily_requests: number; concurrency: 1
}
interface Entry {
  user: string; channel: Channel; since: number; model_since: number | null
  delivery_since: number | null; manual_since: number | null; review_since: number | null
  auto_due: number | null; trigger: string | null; cutoff: number | null; currency: string; timezone: string; id: string | null; day: string | null
  version: number | null; status: string | null; reason: string | null
  count: number | null; partial: boolean; micros: number | null; retry: boolean
  next_day: string; next_at: string; eligible: boolean; actual_model?: string | null
}
interface View {
  material_modes: string[]
  extractors: { profile: string; model: string; currency: string; verified: boolean; verification: string }[]
  profiles: { profile: string; model: string; verified: boolean; manual_only?: boolean }[]
  skill_version?: string
  revision: number; config: Config; approved: boolean; entries: Entry[]; total: number
  model: null | { model: string; endpoint: string; currency: string; output: number;
    rates: Record<string, number | null> }
  capabilities: Record<Channel, string>
  usage: { today_micros: number; retained_micros: number; today_requests: number; retained_requests: number }
}
const data = ref<View>()
const page = ref(1)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const selected = ref<Entry>()
const day = ref('')
const selectedProfile = ref('')
const materialMode = ref('chat')
const extractionProfile = ref('')
const dates = ref<{ day: string; count: number }[]>([])
interface Plan {
  day: string; start: number; end: number; cutoff: number; existing_cutoff: number | null;
  first: number | null; last: number | null; count: number; version: number; reason: string | null;
  partial: boolean; capture_gaps: number; state: string | null; existing: string | null; article: boolean;
  profile?: string; model?: string | null; skill_version?: string | null
  material_mode?: string; extraction_profile?: string | null
  materials?: Record<string, number | string | null>
  stage_quotes?: { purpose: string; profile: string; model: string; currency: string;
    input_bound: number; output_bound: number; native: number; usd: number }[]
  available?: { requests?: number; native?: number; blocked?: boolean; system_ready?: boolean } | null
  quote: { native: number; usd: number; currency: string } | null
}
const plan = ref<Plan>()
const article = ref<{ title: string; body: string }>()
type Operation = 'disable' | 'generate' | 'generate_and_send' | 'send_existing' |
  'auto_on' | 'auto_off' | 'cancel_delivery' | 'delete_article' | 'retry'
const reasons: Record<string, string> = {
  authorization_changed: '授权已变化', future_date: '日期尚未发生', material_unavailable: '没有仍在期限内的授权素材',
  snapshot_changed: '素材已变化，请重新预检', role_version_changed: '历史人物版本不可核实',
  waiting_context: '等待近期微信会话', waiting_limit: '等待微信会话恢复', delivery_unknown: '发送结果未知',
  delivery_pending_or_unknown: '尚有在途或未知片段', model_unavailable: '创作模型配置不可用',
  provider_consent_changed: '需要重新确认模型授权', manual_delivery_not_consented: '缺少手动投递授权',
  provider_grant_required: '请让所属账号发送 /daily-writing model mistral 并完成授权',
  daily_attempt_already_used: '已用过该日期的生成次数', budget_denied: '预算不足或暂时冻结',
}
const limits = [
  ['retention_hours', '素材保留小时', 24, 720], ['article_days', '作品保留天数', 1, 365],
  ['catchup_hours', '补跑窗口小时', 1, 24], ['history', '参考旧作篇数', 0, 7],
  ['part_bytes', '分片字节数', 256, 4000], ['delivery_hours', '投递有效小时', 1, 168], ['per_article', '单篇额度（配置币种微单位）', 0, 10000000],
  ['per_user', '单用户每日额度（配置币种微单位）', 0, 50000000],
  ['daily_budget', '全局每日额度（配置币种微单位）', 0, 500000000],
  ['daily_requests', '每日请求数', 0, 1000],
] as const
const labels: Record<string, string> = {
  pending: '待生成', skipped: '已跳过', generating: '生成中', generated: '文集可读',
  delivery_pending: '待发送', delivering: '发送中', delivered: '接口已受理',
  failed: '失败', waiting_context: '等待微信会话', waiting_limit: '微信会话受限', partial: '部分受理', unknown: '结果未知', cancelled: '已取消',
}
const date = (value: number | null) => value ? new Date(value * 1000).toLocaleString() : '—'
const cost = (value: number, currency?: string) => ((currency || data.value?.config.currency) === 'CNY' ? '¥' : '$') + (value / 1000000).toFixed(4)
async function action(fn: () => Promise<void>) {
  loading.value = true
  error.value = ''
  notice.value = ''
  try { await fn() } catch (reason) {
    if (reason !== 'cancel' && reason !== 'close') error.value = reason instanceof Error ? (reasons[reason.message] ?? reason.message) : String(reason)
  } finally { loading.value = false }
}
async function read() { data.value = await request<View>(`daily-writing?page=${page.value}`) }
async function refresh() { await action(read) }
async function save() {
  await action(async () => {
    if (!data.value) return
    await request('daily-writing/config', { revision: data.value.revision, config: data.value.config })
    await read()
    notice.value = '配置已保存'
  })
}
function query(entry: Entry) {
  return new URLSearchParams({ channel: entry.channel, user: entry.user })
}
function localToday(entry: Entry) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    year: 'numeric', month: '2-digit', day: '2-digit', timeZone: entry.timezone,
  }).formatToParts(new Date())
  return ['year', 'month', 'day'].map(field => parts.find(p => p.type === field)?.value).join('-')
}
async function preflight() {
  if (!selected.value || !day.value) return
  const params = query(selected.value)
  params.set('day', day.value)
  if (selectedProfile.value) params.set('profile', selectedProfile.value)
  params.set('material_mode', materialMode.value)
  if (materialMode.value === 'literary' && extractionProfile.value) params.set('extraction_profile', extractionProfile.value)
  plan.value = await request<Plan>('daily-writing/preview?' + params.toString())
}
async function inspect(entry: Entry) {
  await action(async () => {
    selected.value = entry
    day.value = localToday(entry)
    selectedProfile.value = data.value?.config.profile || ''
    materialMode.value = 'chat'
    extractionProfile.value = data.value?.extractors[0]?.profile || ''
    plan.value = undefined
    article.value = undefined
    const params = query(entry).toString()
    const pages = await Promise.all([1, 2, 3, 4].map(page =>
      request<{ dates: typeof dates.value }>(`daily-writing/dates?${params}&page=${page}`)))
    dates.value = pages.flatMap(page => page.dates)
    await preflight()
  })
}
async function changeDay() {
  article.value = undefined
  plan.value = undefined
  await action(preflight)
}
function changeMode() {
  if (materialMode.value !== 'literary') extractionProfile.value = ''
  changeDay()
}
async function readArticle() {
  await action(async () => {
    if (!selected.value || !plan.value?.existing) return
    const params = query(selected.value)
    params.set('article', plan.value.existing)
    article.value = await request('daily-writing/article?' + params.toString())
  })
}
async function operate(entry: Entry, operation: Operation) {
  await action(async () => {
    const prompts: Record<Operation, string> = {
      disable: '关闭订阅并删除对应素材、作品及待发任务？',
      generate: '为所选日期创建一次文学创作任务？',
      generate_and_send: '为所选日期创作并按手动许可投递？',
      send_existing: '按手动许可推送已保存的作品？',
      retry: '重新排队明确遭拒的原分片？',
      auto_on: '激活此账号的每日自动推送？',
      auto_off: '关闭此账号的每日自动推送？',
      cancel_delivery: '取消仍未出站的分片？',
      delete_article: '删除这篇作品并取消待发送分片？',
    }
    const dated = ['generate', 'generate_and_send', 'send_existing'].includes(operation)
    const body = { action: operation, channel: entry.channel, user: entry.user,
      day: dated ? day.value : null,
      profile: ['generate', 'generate_and_send'].includes(operation) ? selectedProfile.value || null : null,
      material_mode: ['generate', 'generate_and_send'].includes(operation) ? materialMode.value : 'chat',
      extraction_profile: ['generate', 'generate_and_send'].includes(operation) && materialMode.value === 'literary' ? extractionProfile.value || null : null,
      article: ['retry', 'cancel_delivery', 'delete_article'].includes(operation) ?
        (selected.value?.user === entry.user ? plan.value?.existing || entry.id : entry.id) : null }
    const result = await request<{ confirmation: string; preview?: Plan }>('daily-writing/confirm', body)
    const frozen = result.preview
    const details = frozen ? ` ${frozen.day}${frozen.model ? ' · ' + frozen.model : ''}${frozen.skill_version ? ' · 写作 Skill v' + frozen.skill_version : ''} · 截止 ${date(frozen.existing_cutoff || frozen.cutoff)} · ${frozen.count} 条${frozen.partial ? ' · 部分覆盖' : ''}${frozen.quote ? ' · 最高约 ' + cost(frozen.quote.native, frozen.quote.currency) : ''}` : ''
    await ElMessageBox.confirm(prompts[operation] + details, '每日文学创作', { type: 'warning' })
    const outcome = await request<{ already_delivered: boolean }>('daily-writing/operation', { ...body, confirmation: result.confirmation })
    await read()
    if (selected.value?.user === entry.user) {
      selected.value = data.value?.entries.find(row => row.user === entry.user)
      if (selected.value && day.value) await preflight()
      if (operation === 'delete_article') article.value = undefined
    }
    notice.value = outcome.already_delivered ? '渠道已受理，无需再次发送' : '操作已受理'
  })
}
defineExpose({ refresh })
onMounted(refresh)
</script>

<template>
  <section class="sheet writing" v-loading="loading">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-alert v-if="notice" :title="notice" type="success" :closable="false" />
    <p><span v-if="data?.skill_version">写作 Skill v{{ data.skill_version }} · </span>作品可通过 /daily-writing list 在所属账号查看。</p>
    <template v-if="data">
      <p>今日预估用量 {{ data.usage.today_requests }} 次，{{ cost(data.usage.today_micros) }}。
        保留期内 {{ data.usage.retained_requests }} 次，{{ cost(data.usage.retained_micros) }}。</p>
      <p>QQ {{ data.capabilities.qq === 'ready' ? '适配器就绪' : '主动发送暂不可用' }} · iLink {{ data.capabilities.ilink === 'conditional' ? '在线，需近期会话凭证' : '等待近期会话' }}。</p>
      <p v-if="data.model">
        {{ data.model.model }} · {{ data.model.endpoint }} · JSON · 上限 {{ data.model.output }} Token
        · 每百万 Token 输入 {{ cost(data.model.rates.input ?? 0, data.model.currency) }}、输出 {{ cost(data.model.rates.output ?? 0, data.model.currency) }}、
        缓存读取 {{ cost(data.model.rates.cached ?? 0, data.model.currency) }}、写入 {{ cost(data.model.rates.write ?? 0, data.model.currency) }}。
      </p>
      <p v-else>创作模型尚未通过本机配置校验。</p>
      <el-form class="writing-grid" label-position="top" @submit.prevent="save">
        <el-form-item label="模块开关">
          <el-switch v-model="data.config.enabled" :disabled="!data.approved && !data.config.enabled" />
        </el-form-item>
        <el-form-item label="素材采集"><el-switch v-model="data.config.capture_enabled" /></el-form-item>
        <el-form-item label="每日自动任务总开关"><el-switch v-model="data.config.auto_enabled" /></el-form-item>
        <el-form-item label="额度币种">
          <el-select v-model="data.config.currency">
            <el-option label="USD 美元" value="USD" /><el-option label="CNY 人民币" value="CNY" />
          </el-select>
        </el-form-item>
        <el-form-item label="创作模型 Profile">
          <el-select v-model="data.config.profile" aria-label="创作模型 Profile">
            <el-option v-if="!data.profiles.some(p => p.profile === data?.config.profile)"
                       :label="data.config.profile" :value="data.config.profile" />
            <el-option v-for="profile in data.profiles.filter(p => !p.manual_only)" :key="profile.profile" :value="profile.profile"
                       :label="`${profile.profile} · ${profile.model}`" :disabled="!profile.verified" />
          </el-select>
        </el-form-item>
        <el-form-item label="IANA 时区"><el-input v-model="data.config.timezone" data-testid="daily-writing-zone" /></el-form-item>
        <el-form-item label="当地触发时间"><el-input v-model="data.config.at" type="time" /></el-form-item>
        <el-form-item v-for="[key, label, min, max] in limits" :key="key" :label="label">
          <el-input-number v-model="data.config[key]" :min="min" :max="max" />
        </el-form-item>
        <el-form-item label="文章投递总开关"><el-switch v-model="data.config.delivery" /></el-form-item>
        <el-form-item label="文章投递渠道">
          <el-checkbox-group v-model="data.config.channels">
            <el-checkbox value="qq">QQ</el-checkbox>
            <el-checkbox value="ilink">iLink</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="生成并发"><el-input :model-value="data.config.concurrency" disabled /></el-form-item>
        <el-form-item><el-button type="primary" native-type="submit" :loading="loading">保存配置</el-button></el-form-item>
      </el-form>
      <h2>订阅与最近任务</h2>
      <section v-if="selected" class="day-panel">
        <h3>指定日期创作</h3>
        <p>{{ selected.channel }} · {{ selected.user }}</p>
        <div class="writing-grid">
          <el-form-item label="素材日期">
            <el-input v-model="day" data-testid="writing-target-date" type="date" @change="changeDay" />
          </el-form-item>
          <el-form-item label="可用日期">
            <el-select v-model="day" aria-label="可用日期" @change="changeDay" no-data-text="暂无授权素材">
              <el-option v-for="item in dates" :key="item.day" :label="`${item.day} · ${item.count} 条`" :value="item.day" />
            </el-select>
          </el-form-item>
          <el-form-item label="本次生成模型">
            <el-select v-model="selectedProfile" aria-label="本次生成模型" @change="changeDay">
              <el-option v-if="!data.profiles.some(p => p.profile === data?.config.profile)"
                         :label="data.config.profile" :value="data.config.profile" />
              <el-option v-for="profile in data.profiles" :key="profile.profile" :value="profile.profile"
                         :label="profile.model" :disabled="!profile.verified" />
            </el-select>
          </el-form-item>
          <el-form-item label="素材模式">
            <el-select v-model="materialMode" aria-label="素材模式" @change="changeMode">
              <el-option label="Chat · 直接读聊天" value="chat" />
              <el-option label="Memory · 只读合法归档" value="memory" />
              <el-option label="Literary · 独立提炼" value="literary" />
            </el-select>
          </el-form-item>
          <el-form-item v-if="materialMode === 'literary'" label="文学提炼档案">
            <el-select v-model="extractionProfile" aria-label="文学提炼档案" no-data-text="未配置独立提炼器" @change="changeDay">
              <el-option v-for="item in data.extractors" :key="item.profile" :value="item.profile"
                         :label="`${item.profile} · ${item.model}`" />
            </el-select>
          </el-form-item>
        </div>
        <p v-if="materialMode === 'literary' && !data.extractors.length" class="writing-hint">
          Literary 暂不可用：未配置独立提炼器。不会偷偷回退 Chat。
        </p>
        <p class="writing-hint">
          素材处理授权须由所属账号发送：
          /daily-writing processing extract、
          /daily-writing processing memory &lt;作者档案&gt;、
          /daily-writing processing literary &lt;作者档案&gt;。
        </p>
        <template v-if="plan">
          <p aria-live="polite">
            {{ plan.day }} · {{ plan.count }} 条 · {{ plan.partial ? '部分覆盖' : '完整覆盖' }}
            · 截止 {{ date(plan.existing_cutoff || plan.cutoff) }} · {{ plan.state ? labels[plan.state] : '尚无任务' }}
            <span v-if="plan.model"> · {{ plan.model }}</span>
            <span v-if="plan.skill_version"> · 写作 Skill v{{ plan.skill_version }}</span>
            <span v-if="plan.reason"> · {{ reasons[plan.reason] || plan.reason }}</span>
            <span v-if="plan.quote"> · 最高约 {{ cost(plan.quote.native, plan.quote.currency) }}</span>
          </p>
          <p v-if="plan.materials" class="writing-hint">
            素材明细：
            <span v-for="(value, key) in plan.materials" :key="key">{{ key }}={{ value }} </span>
          </p>
          <p v-if="plan.stage_quotes?.length" class="writing-hint">
            分阶段报价：
            <span v-for="stage in plan.stage_quotes" :key="stage.purpose">
              {{ stage.purpose }} {{ stage.model }} {{ stage.input_bound }}+{{ stage.output_bound }} tokens
              {{ cost(stage.native, stage.currency) }}；
            </span>
            <span v-if="plan.available">剩余请求 {{ plan.available.requests }} · 剩余额度 {{ cost(plan.available.native || 0) }} · 系统预算 {{ plan.available.system_ready ? '可用' : '不足' }}</span>
          </p>
          <p class="writing-hint" data-testid="writing-blocked-reason">
            <template v-if="!data.approved">生成按钮已禁用：缺少独立部署批准。</template>
            <template v-else-if="!data.config.enabled">生成按钮已禁用：创作模块未开启。</template>
            <template v-else-if="plan.reason">生成按钮已禁用：{{ reasons[plan.reason] || plan.reason }}。</template>
            <template v-else-if="plan.existing">生成按钮已禁用：该日期已有任务（{{ plan.state ? (labels[plan.state] || plan.state) : '状态未知' }}）。</template>
            <template v-else>生成按钮可用。</template>
            <template v-if="!selected.manual_since"> 推送按钮已禁用：用户未授权手动投递。</template>
            <template v-else-if="!data.config.delivery"> 推送按钮已禁用：文章投递总开关未开启。</template>
          </p>
          <div class="day-actions">
            <el-button :disabled="loading || !data.approved || !data.config.enabled || !!plan.reason || !!plan.existing"
                       @click="operate(selected, 'generate')">仅生成</el-button>
            <el-button :disabled="loading || !data.approved || !data.config.enabled || !!plan.reason || !!plan.existing || !selected.manual_since || !data.config.delivery"
                       @click="operate(selected, 'generate_and_send')">生成并推送</el-button>
            <el-button :disabled="loading || !plan.article || !selected.manual_since || !data.config.delivery || plan.state === 'delivered' || plan.state === 'unknown'"
                       @click="operate(selected, 'send_existing')">推送已有作品</el-button>
            <el-button :disabled="loading || !plan.article || !selected.review_since" @click="readArticle">预览作品</el-button>
            <el-button :disabled="loading || !plan.article" @click="operate(selected, 'cancel_delivery')">取消未发送</el-button>
            <el-button type="danger" :disabled="loading || !plan.article || !selected.review_since"
                       @click="operate(selected, 'delete_article')">删除作品</el-button>
          </div>
        </template>
        <article v-if="article" class="private-article">
          <h3>{{ article.title }}</h3><pre>{{ article.body }}</pre>
        </article>
      </section>
      <el-table :data="data.entries" empty-text="暂无订阅">
        <el-table-column label="账号" min-width="190"><template #default="{ row }">{{ row.channel }} · {{ row.user }}</template></el-table-column>
        <el-table-column label="创作 / 模型 / 投递授权" min-width="210">
          <template #default="{ row }">{{ date(row.since) }}<br>{{ date(row.model_since) }}<br>{{ date(row.delivery_since) }}</template>
        </el-table-column>
        <el-table-column label="下次计划" min-width="180">
          <template #default="{ row }">{{ row.next_day }}<br>{{ row.next_at }}</template>
        </el-table-column>
        <el-table-column label="最近作品" min-width="190">
          <template #default="{ row }">
            {{ row.day || '—' }} · {{ labels[row.status] || '—' }}<br>
            {{ row.count ?? '—' }} 条 {{ row.partial ? ' · 部分覆盖' : '' }} · VERA v{{ row.version ?? '—' }}
            <span v-if="row.actual_model"> · {{ row.actual_model }}</span>
            <br>{{ reasons[row.reason] || row.reason || '' }} {{ row.micros == null ? '' : cost(row.micros, row.currency) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" min-width="240">
          <template #default="{ row }">
            <el-button link :disabled="loading" @click="inspect(row)">选择日期</el-button>
            <el-button link :disabled="loading || !row.delivery_since || !row.eligible"
                       @click="operate(row, row.auto_due ? 'auto_off' : 'auto_on')">{{ row.auto_due ? '关闭每日' : '激活每日' }}</el-button>
            <el-button link :disabled="loading || !row.retry || !data.approved || !data.config.delivery"
                       @click="operate(row, 'retry')">重试发送</el-button>
            <el-button link type="danger" :disabled="loading" @click="operate(row, 'disable')">关闭订阅</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="data.total > 20" v-model:current-page="page" :page-size="20"
                     :total="data.total" layout="prev, pager, next" @current-change="refresh" />
    </template>
  </section>
</template>

<style scoped>
.writing { padding: 1.25rem; min-width: 0; }
.writing-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(176px, 1fr)); gap: 0 1rem; }
.day-panel { margin: 1rem 0; }
.day-actions { display: flex; flex-wrap: wrap; gap: .5rem; }
.day-actions :deep(.el-button + .el-button) { margin-left: 0; }
.private-article pre { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; }
.writing .el-alert + .el-alert { margin-top: .5rem; }
.writing .el-pagination { margin-top: 1rem; }
</style>
