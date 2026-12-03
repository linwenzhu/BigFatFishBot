<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ElMessageBox, ElNotification } from 'element-plus'
import { download, request } from './api'

interface Counts {
  turns: number; rated: number; good: number; bad: number; evaluated: number; rewrites: number
  coverage: number | null; positive_rate: number | null
}
interface Summary extends Counts {
  authorized: number; retention: string; tag_options: Record<string, string[]>;
  personas: (Counts & { persona: string; version: number })[]; channels: Record<string, Counts>
  trend_7: Record<string, Counts>; trend_30: Record<string, Counts>; tags: Record<string, number>
}
interface Turn {
  event_id: string; user: string; persona: string; version: number; channel: string; created: number
  sentiment: string; status: string; labels: string[]; rewrite: boolean; configured_model: string
  generation: Record<string, unknown>; length: number | null; fragments: number | null
}
interface Detail extends Turn {
  question: string; reply: string; confirmed_fragments: string[] | null
  suggested_labels: string[]; review_note: string; review_rewrite: string
  feedback: { kind: string; created: number; note: string }[]
  candidates: { id: string; kind: string; version: number; guidance: { proposal?: string; verification?: string } }[]
}

const channels: Record<string, string> = { qq: 'QQ', ilink: '微信 iLink', unknown: '未知' }
const votes: Record<string, string> = { good: '好评', bad: '差评', unrated: '未评价', feedback: '反馈', rewrite: '人工修正' }
const states: Record<string, string> = { pending: '待审核', reviewed: '已审核', excluded: '已排除', candidate: '候选案例' }
const sets: Record<string, string> = { positive: '优质回复库', failure: '错误案例库', rewrite: '人工修正库' }
const candidateKinds: Record<string, string> = {
  prompt_patch: '提示词草案', dialogue_example: '对话示例草案', expression_rule: '表达规则草案',
  regression: '回归用例草案', retrieval: '检索样例草案',
}
const filters = ref<Record<string, string>>({})
const schema = [
  ['user', '用户脱敏编号'], ['persona', '人格 ID'], ['version', '人格版本'],
  ['skill_version', 'Skill 版本'], ['engine', '实际引擎'], ['actual_model', '实际模型'], ['label', '问题标签'],
]
const overview = ref<Summary>()
const rows = ref<Turn[]>([])
const offset = ref(0)
const total = ref(0)
const days = ref('7')
const format = ref('jsonl')
const raw = ref(false)
const selected = ref<Detail>()
const review = ref({ status: 'pending', labels: [] as string[], note: '', rewrite: '' })
const candidateKind = ref('regression')
const error = ref('')
const busy = ref(false)
const labelOptions = computed(() => {
  const tags = overview.value?.tag_options || {}
  return [...(tags.common || []), ...(tags[selected.value?.persona || ''] || [])]
})
const dateFormat = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short' })
const date = (seconds: number) => dateFormat.format(seconds * 1000)
const rate = (ratio: number | null) => ratio == null ? '—' : (ratio * 100).toFixed(1) + '%'
const trend = computed(() => Object.entries((days.value === '7' ? overview.value?.trend_7 : overview.value?.trend_30) || {})
  .map(([day, counts]) => ({ day, ...counts })))

function criteria() {
  const content: Record<string, string | number | boolean> = {}
  for (const [key, value] of Object.entries(filters.value)) {
    if (!value) continue
    if (key === 'since' || key === 'until') {
      content[key] = Math.floor(Date.parse(value + (key === 'since' ? 'T00:00:00+08:00' : 'T23:59:59+08:00')) / 1000)
    } else if (key === 'version') content.version = Number(value)
    else if (key === 'rewrite') content.rewrite = value === 'yes'
    else content[key] = value
  }
  return content
}

async function load(reset = false) {
  if (reset) offset.value = 0
  error.value = ''
  busy.value = true
  try {
    const query = new URLSearchParams({ offset: String(offset.value) })
    for (const [key, value] of Object.entries(criteria())) query.set(key, String(value))
    const [summary, list] = await Promise.all([
      request<Summary>('quality'), request<{ rows: Turn[]; total: number }>('quality/turns?' + query),
    ])
    overview.value = summary
    rows.value = list.rows
    total.value = list.total
  } catch (err) { error.value = err instanceof Error ? err.message : '暂时无法读取质量语料' }
  finally { busy.value = false }
}

async function detail(row: Turn) {
  try {
    const result = await request<Detail>('quality/turns/' + row.channel + '/' + row.event_id)
    selected.value = result
    review.value = { status: result.status, labels: [...result.labels], note: result.review_note, rewrite: result.review_rewrite }
  } catch (err) { if (err instanceof Error) ElNotification.error(err.message) }
}

async function confirmed(body: object, message: string) {
  await ElMessageBox.confirm(message, '确认质量操作', { confirmButtonText: '确认', cancelButtonText: '取消' })
  const { confirmation } = await request<{ confirmation: string }>('confirmation', body)
  return { ...body, confirmation }
}

async function save(action: 'quality_review' | 'quality_candidate') {
  const turn = selected.value
  if (!turn) return
  try {
    const body = {
      action, channel: turn.channel, task: turn.event_id,
      ...(action === 'quality_review' ? { quality_review: review.value } : { candidate_kind: candidateKind.value }),
    }
    await request('operations', await confirmed(body, action === 'quality_review' ? '保存这条语料的人工审核？' : '根据问题标签生成待审草案？'))
    await detail(turn)
    await load()
    ElNotification.success('已保存')
  } catch (err) { if (err instanceof Error) ElNotification.error(err.message) }
}

async function exportTurns() {
  try {
    const body = { action: 'quality_export', quality_filter: criteria(), quality_format: format.value, quality_raw: raw.value }
    const message = raw.value ? '将导出指定渠道、单一用户的受保护正文。' : '将导出筛选后的脱敏元数据。'
    await download('operations', await confirmed(body, message + (overview.value?.retention || '')), 'bigfatfish-quality.' + format.value)
  } catch (err) { if (err instanceof Error) ElNotification.error(err.message) }
}

onMounted(() => load())
</script>

<template>
  <el-alert v-if="error" :title="error" type="error" :closable="false" />
  <section v-if="overview" class="metric-grid">
    <article class="sheet metric"><small>质量授权用户</small><strong>{{ overview.authorized }}</strong></article>
    <article class="sheet metric"><small>有效语料</small><strong>{{ overview.turns }}</strong><span>评价覆盖 {{ rate(overview.coverage) }} · {{ overview.evaluated }} 轮</span></article>
    <article class="sheet metric"><small>有效好评率</small><strong>{{ rate(overview.positive_rate) }}</strong><span>{{ overview.good }} 好评 · {{ overview.bad }} 差评 · {{ overview.rated }} 个样本</span></article>
    <article class="sheet metric"><small>人工修正</small><strong>{{ overview.rewrites }}</strong></article>
  </section>
  <section class="sheet details">
    <h2>授权语料</h2>
    <div class="quality-filters">
      <label>渠道<select v-model="filters.channel"><option value="">全部</option><option v-for="(v,k) in channels" :key="k" :value="k">{{ v }}</option></select></label>
      <label v-for="[key, title] in schema" :key="key">{{ title }}<input v-model="filters[key]" /></label>
      <label>起始日<input v-model="filters.since" type="date" /></label>
      <label>截止日<input v-model="filters.until" type="date" /></label>
      <label>评价<select v-model="filters.sentiment"><option value="">全部</option><option value="good">好评</option><option value="bad">差评</option><option value="unrated">未评价</option></select></label>
      <label>审核<select v-model="filters.status"><option value="">全部</option><option v-for="(v,k) in states" :key="k" :value="k">{{ v }}</option></select></label>
      <label>人工修正<select v-model="filters.rewrite"><option value="">全部</option><option value="yes">有</option><option value="no">无</option></select></label>
      <label>数据集<select v-model="filters.dataset"><option value="">全部</option><option v-for="(v,k) in sets" :key="k" :value="k">{{ v }}</option></select></label>
    </div>
    <div class="filters">
      <el-button type="primary" :loading="busy" @click="load(true)">筛选语料</el-button>
      <el-button @click="filters = {}; load(true)">重置</el-button>
      <label class="quality-export">导出格式 <select v-model="format"><option>jsonl</option><option>json</option><option>csv</option><option>xlsx</option></select></label>
      <el-checkbox v-model="raw">包含指定用户的正文</el-checkbox>
      <el-button @click="exportTurns">导出当前筛选</el-button>
    </div>
    <el-table :data="rows" empty-text="暂无授权语料">
      <el-table-column label="渠道" width="100"><template #default="{row}">{{ channels[row.channel] }}</template></el-table-column>
      <el-table-column label="脱敏编号" prop="user" min-width="175" />
      <el-table-column label="人格" min-width="130"><template #default="{row}">{{ row.persona }} v{{ row.version }}</template></el-table-column>
      <el-table-column label="实际模型" min-width="120"><template #default="{row}">{{ row.generation.actual_model || '未知' }}</template></el-table-column>
      <el-table-column label="评价" width="85"><template #default="{row}">{{ votes[row.sentiment] }}</template></el-table-column>
      <el-table-column label="审核" width="95"><template #default="{row}">{{ states[row.status] }}</template></el-table-column>
      <el-table-column label="生成时间" min-width="125"><template #default="{row}">{{ date(row.created) }}</template></el-table-column>
      <el-table-column label="查看" width="90"><template #default="{row}"><el-button link @click="detail(row)">详情</el-button></template></el-table-column>
    </el-table>
    <div class="pager">
      <el-button :disabled="offset === 0" @click="offset -= 50; load()">上一页</el-button>
      <el-button :disabled="offset + 50 >= total" @click="offset += 50; load()">下一页</el-button>
    </div>
  </section>
  <section v-if="overview" class="sheet details">
    <h2>评价趋势与分布</h2>
    <label class="quality-export">日期范围 <select v-model="days"><option value="7">近 7 天</option><option value="30">近 30 天</option></select></label>
    <el-table :data="trend" empty-text="暂无趋势">
      <el-table-column prop="day" label="日期" /><el-table-column prop="rated" label="有好差评" />
      <el-table-column prop="good" label="好评" /><el-table-column prop="bad" label="差评" />
    </el-table>
    <el-table :data="overview.personas" empty-text="暂无人格评价">
      <el-table-column label="人格版本"><template #default="{row}">{{ row.persona }} v{{ row.version }}</template></el-table-column>
      <el-table-column prop="turns" label="语料" /><el-table-column prop="rated" label="有好差评" />
      <el-table-column label="好评率"><template #default="{row}">{{ rate(row.positive_rate) }}</template></el-table-column>
    </el-table>
    <el-table :data="Object.entries(overview.channels).map(([key,value]) => ({ channel: channels[key], ...value }))">
      <el-table-column prop="channel" label="渠道" /><el-table-column prop="turns" label="语料" />
      <el-table-column prop="good" label="好评" /><el-table-column prop="bad" label="差评" />
    </el-table>
  </section>
  <el-dialog :model-value="Boolean(selected)" width="min(94vw, 780px)" title="授权语料详情" @close="selected = undefined">
    <div v-if="selected" class="quality-detail">
      <small>{{ channels[selected.channel] }} · {{ selected.persona }} v{{ selected.version }} · {{ date(selected.created) }}</small>
      <h3>用户输入</h3><pre>{{ selected.question }}</pre>
      <h3>平台确认受理的回复</h3>
      <ol v-if="selected.confirmed_fragments"><li v-for="(part,index) in selected.confirmed_fragments" :key="index"><pre>{{ part }}</pre></li></ol>
      <pre v-else>{{ selected.reply }}</pre>
      <h3>评价</h3>
      <p v-for="item in selected.feedback" :key="item.kind">{{ votes[item.kind] }} {{ item.note }}</p>
      <p v-if="selected.suggested_labels.length">待人工确认的建议标签 {{ selected.suggested_labels.join('、') }}</p>
      <details><summary>版本和交付元数据</summary><pre>{{ JSON.stringify(selected.generation, null, 2) || '未知' }}</pre></details>
      <el-form label-position="top">
        <el-form-item label="审核状态"><el-select v-model="review.status"><el-option v-for="(v,k) in states" :key="k" :value="k" :label="v" /></el-select></el-form-item>
        <el-form-item label="人工标签"><el-select v-model="review.labels" multiple filterable><el-option v-for="tag in labelOptions" :key="tag" :value="tag" :label="tag" /></el-select></el-form-item>
        <el-form-item label="审核备注"><el-input v-model="review.note" type="textarea" :maxlength="1000" /></el-form-item>
        <el-form-item label="人工修正"><el-input v-model="review.rewrite" type="textarea" :maxlength="3000" /></el-form-item>
      </el-form>
      <div class="filters">
        <el-button type="primary" @click="save('quality_review')">保存审核</el-button>
        <label class="quality-export">候选类型 <select v-model="candidateKind"><option v-for="(v,k) in candidateKinds" :key="k" :value="k">{{ v }}</option></select></label>
        <el-button @click="save('quality_candidate')">生成待审草案</el-button>
      </div>
      <details v-for="item in selected.candidates" :key="item.id">
        <summary>{{ candidateKinds[item.kind] }} v{{ item.version }}</summary>
        <p>{{ item.guidance.proposal }}</p><small>{{ item.guidance.verification }}</small>
      </details>
    </div>
  </el-dialog>
</template>

<style scoped>
.quality-filters { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin: 12px 0; }
.quality-filters label { display: grid; gap: 5px; font-size: 13px; color: var(--el-text-color-regular); }
.quality-filters input, .quality-filters select, .quality-export select {
  min-width: 0; border: 1px solid var(--el-border-color); border-radius: 5px;
  min-height: 32px; padding: 0 8px; background: var(--el-bg-color); color: var(--el-text-color-primary);
}
.quality-export { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; }
.quality-detail pre { white-space: pre-wrap; overflow-wrap: anywhere; padding: 8px 12px; background: var(--el-fill-color-light); }
.quality-detail h3 { margin: 16px 0 6px; }
</style>
