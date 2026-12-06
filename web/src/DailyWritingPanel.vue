<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessageBox } from 'element-plus'
import { request } from './api'

type Channel = 'qq' | 'ilink'
interface Config {
  enabled: boolean; profile: string; timezone: string; at: string; retention_hours: number
  article_days: number; catchup_hours: number; history: number; part_bytes: number
  delivery: boolean; channels: Channel[]; per_article: number; per_user: number
  daily_budget: number; daily_requests: number; concurrency: 1
}
interface Entry {
  user: string; channel: Channel; since: number; model_since: number | null
  delivery_since: number | null; id: string | null; day: string | null
  version: number | null; status: string | null; reason: string | null
  count: number | null; partial: boolean; micros: number | null; retry: boolean
  next_day: string; next_at: string; eligible: boolean
}
interface View {
  profiles: { profile: string; model: string; verified: boolean }[]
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
const preview = ref('')
const limits = [
  ['retention_hours', '素材保留小时', 24, 72], ['article_days', '作品保留天数', 1, 30],
  ['catchup_hours', '补跑窗口小时', 1, 24], ['history', '参考旧作篇数', 0, 7],
  ['part_bytes', 'QQ 分片字节数', 256, 4000], ['per_article', '单篇额度（微美元）', 0, 10000000],
  ['per_user', '单用户每日额度（微美元）', 0, 50000000],
  ['daily_budget', '全局每日额度（微美元）', 0, 500000000],
  ['daily_requests', '每日请求数', 0, 1000],
] as const
const labels: Record<string, string> = {
  pending: '待生成', skipped: '已跳过', generating: '生成中', generated: '文集可读',
  delivery_pending: '待发送', delivering: '发送中', delivered: '接口已受理',
  failed: '失败', partial: '部分受理', unknown: '结果未知', cancelled: '已取消',
}
const date = (value: number | null) => value ? new Date(value * 1000).toLocaleString() : '—'
const cost = (value: number) => '$' + (value / 1000000).toFixed(4)
async function action(fn: () => Promise<void>) {
  loading.value = true
  error.value = ''
  notice.value = ''
  try { await fn() } catch (reason) {
    if (reason !== 'cancel' && reason !== 'close') error.value = reason instanceof Error ? reason.message : String(reason)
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
async function inspect(entry: Entry) {
  await action(async () => {
    const result = await request<{ count: number; day: string; version: number | null }>(
      `daily-writing/preview?channel=${entry.channel}&user=${entry.user}`,
    )
    preview.value = `${result.day} · ${result.count} 条素材 · 角色版本 ${result.version ?? '—'}`
  })
}
async function operate(entry: Entry, operation: 'disable' | 'generate' | 'retry') {
  await action(async () => {
    const prompts = {
      disable: '关闭订阅并删除对应素材、作品及待发任务？',
      generate: '确认按现有授权和额度将昨日文章排入任务？',
      retry: '确认重新排队明确遭拒的原分片？',
    }
    await ElMessageBox.confirm(prompts[operation], '每日文学创作', { type: 'warning' })
    const body = { action: operation, channel: entry.channel, user: entry.user,
      article: operation === 'retry' ? entry.id : null }
    const { confirmation } = await request<{ confirmation: string }>('daily-writing/confirm', body)
    await request('daily-writing/operation', { ...body, confirmation })
    await read()
    notice.value = '操作已受理'
  })
}
defineExpose({ refresh })
onMounted(refresh)
</script>

<template>
  <section class="sheet writing" v-loading="loading">
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    <el-alert v-if="notice" :title="notice" type="success" :closable="false" />
    <p>文学质量尚未实测。作品可通过 /daily-writing list 在所属账号查看。</p>
    <template v-if="data">
      <p>今日预估用量 {{ data.usage.today_requests }} 次，{{ cost(data.usage.today_micros) }}。
        保留期内 {{ data.usage.retained_requests }} 次，{{ cost(data.usage.retained_micros) }}。</p>
      <p>QQ {{ data.capabilities.qq === 'ready' ? '适配器就绪' : '主动发送暂不可用' }} · iLink 仅支持主动取稿。</p>
      <p v-if="data.model">
        {{ data.model.model }} · {{ data.model.endpoint }} · JSON · 上限 {{ data.model.output }} Token
        · 每百万 Token 输入 {{ cost(data.model.rates.input ?? 0) }}、输出 {{ cost(data.model.rates.output ?? 0) }}、
        缓存读取 {{ cost(data.model.rates.cached ?? 0) }}、写入 {{ cost(data.model.rates.write ?? 0) }}。
      </p>
      <p v-else>创作模型尚未通过本机配置校验。</p>
      <el-form class="writing-grid" label-position="top" @submit.prevent="save">
        <el-form-item label="模块开关">
          <el-switch v-model="data.config.enabled" :disabled="!data.approved && !data.config.enabled" />
        </el-form-item>
        <el-form-item label="创作模型 Profile">
          <el-select v-model="data.config.profile" aria-label="创作模型 Profile">
            <el-option v-if="!data.profiles.some(p => p.profile === data?.config.profile)"
                       :label="data.config.profile" :value="data.config.profile" />
            <el-option v-for="profile in data.profiles" :key="profile.profile" :value="profile.profile"
                       :label="`${profile.profile} · ${profile.model}`" :disabled="!profile.verified" />
          </el-select>
        </el-form-item>
        <el-form-item label="IANA 时区"><el-input v-model="data.config.timezone" data-testid="daily-writing-zone" /></el-form-item>
        <el-form-item label="当地触发时间"><el-input v-model="data.config.at" type="time" /></el-form-item>
        <el-form-item v-for="[key, label, min, max] in limits" :key="key" :label="label">
          <el-input-number v-model="data.config[key]" :min="min" :max="max" />
        </el-form-item>
        <el-form-item label="自动发送"><el-switch v-model="data.config.delivery" /></el-form-item>
        <el-form-item label="自动发送渠道">
          <el-checkbox-group v-model="data.config.channels">
            <el-checkbox value="qq">QQ</el-checkbox>
            <el-checkbox value="ilink" disabled>iLink</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="生成并发"><el-input :model-value="data.config.concurrency" disabled /></el-form-item>
        <el-form-item><el-button type="primary" native-type="submit" :loading="loading">保存配置</el-button></el-form-item>
      </el-form>
      <h2>订阅与最近任务</h2>
      <p v-if="preview" aria-live="polite">{{ preview }}</p>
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
            <br>{{ row.reason || '' }} {{ row.micros == null ? '' : cost(row.micros) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" min-width="240">
          <template #default="{ row }">
            <el-button link :disabled="loading" @click="inspect(row)">预检</el-button>
            <el-button link :disabled="loading || !row.eligible || !row.model_since || !data.config.enabled || !data.approved"
                       @click="operate(row, 'generate')">生成昨日</el-button>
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
.writing .el-alert + .el-alert { margin-top: .5rem; }
.writing .el-pagination { margin-top: 1rem; }
</style>
