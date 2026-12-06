<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessageBox, ElNotification } from 'element-plus'
import { ApiError, request } from './api'
import type { EngineProfile, Event, Overview, Persona, ReplyDelivery, Task, Usage, User } from './api'
const QualityPanel = defineAsyncComponent(() => import('./QualityPanel.vue'))
const DailyWritingPanel = defineAsyncComponent(() => import('./DailyWritingPanel.vue'))
const dailyWriting = ref<InstanceType<typeof DailyWritingPanel>>()
const ModelPanel = defineAsyncComponent(() => import('./ModelPanel.vue'))
const RuntimePanel = defineAsyncComponent(() => import('./RuntimePanel.vue'))

const nav = [
  ['overview', '运行总览', '◫'], ['channels', '渠道管理', '⇄'], ['users', '用户管理', '◎'], ['personas', '人格管理', '◇'],
  ['tasks', '消息任务', '≋'], ['usage', '费用与记忆', '▥'], ['models', '模型配置', '◇'], ['runtime', 'Agent Runtime', '◈'], ['quality', '质量管理', '◎'], ['daily-writing', '每日文学创作', '✎'], ['events', '操作日志', '☷'],
]
const titles: Record<string, string> = {
  overview: '运行总览', channels: '渠道管理', users: '用户管理', personas: '人格管理',
  tasks: '消息任务', usage: '费用与记忆', models: '模型配置', runtime: 'Agent Runtime',
  quality: '质量管理', 'daily-writing': '每日文学创作', events: '操作日志',
}
const channels: Record<string, string> = { qq: 'QQ', ilink: '微信 iLink', unknown: '未标记' }
const states: Record<string, string> = {
  pending: '待审批', allowed: '已批准', blocked: '已封禁', received: '已入站',
  processing: '处理中', completed: '已完成', failed: '失败', unknown: '结果未知', cancelled: '已取消',
  ready: '待发', sending: '发送中', accepted: '接口受理', rejected: '已拒绝',
}
const route = useRoute()
const router = useRouter()
const page = computed(() => String(route.name || 'overview'))
const ready = ref(false)
const loading = ref(false)
const error = ref('')
const username = ref('admin')
const password = ref('')
const remember = ref(false)
const overview = ref<Overview>()
const userRows = ref<User[]>([])
const personaRows = ref<Persona[]>([])
const taskRows = ref<Task[]>([])
const events = ref<Event[]>([])
const usage = ref<Usage>()
const days = ref('1')
const channelFilter = ref('')
const taskChannel = ref('')
const stateFilter = ref('')
const userOffset = ref(0)
const grantPersona = ref('')
const enginePersona = ref<Persona>()
const engineDraft = ref<EngineProfile>()
const engineUsers = ref<User[]>([])
const selectedPilot = ref('')
const engineBusy = ref(false)
const deliveryPersona = ref<Persona>()
const deliveryDraft = ref<ReplyDelivery>()
const deliveryBusy = ref(false)
const enginePanel = computed(() => Boolean(enginePersona.value && engineDraft.value))
const lastEngine = (persona: Persona) => persona.conversation_engine?.version
const errorCount = (persona: Persona) =>
  Object.values(persona.conversation_engine?.errors || {}).reduce((a, b) => a + b, 0)
const engineLabels: Record<string, string> = { legacy: 'Legacy', sillytavern: 'SillyTavern' }
const engineName = (key: string) => engineLabels[key] || key
const engineHealthLabels: Record<string, string> = {
  ready: '正常', open: '已熔断', recovering: '待验证恢复', unreachable: '不可达', closed: '已停止', unknown: '待探测',
}
const engineHealth = (status: string) => engineHealthLabels[status] || status
const adapterErrors: Record<string, string> = {
  network: '连接错误', expired: '会话已过期', invalid: '绑定无效', core_unavailable: 'Core 暂不可用', delivery_unknown: '发送结果不明',
}
const channelRows = computed(() => Object.entries(overview.value?.channels || {}).map(([channel, status]) => ({ channel, ...status })))
let requestSequence = 0
const successful = computed(() => overview.value?.tasks.filter(row => row[1] === 'completed').reduce((a, b) => a + b[2], 0) ?? 0)
const total = computed(() => overview.value?.tasks.reduce((a, b) => a + b[2], 0) ?? 0)

const money = (micros: number) => '$' + (micros / 1_000_000).toFixed(4)
const time = (seconds: number) => new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
}).format(seconds * 1000)

async function load() {
  if (!ready.value) return
  const ticket = ++requestSequence
  loading.value = true
  error.value = ''
  try {
    const next = await request<Overview>('overview')
    if (ticket !== requestSequence) return
    overview.value = next
    if (page.value === 'users') {
      const filter = new URLSearchParams({ offset: String(userOffset.value) })
      if (channelFilter.value) filter.set('channel', channelFilter.value)
      if (stateFilter.value) filter.set('state', stateFilter.value)
      userRows.value = await request<User[]>('users?' + filter)
      personaRows.value = await request<Persona[]>('personas')
    }
    if (page.value === 'personas') personaRows.value = await request<Persona[]>('personas')
    if (page.value === 'tasks') taskRows.value = await request<Task[]>('tasks' + (taskChannel.value ? '?channel=' + taskChannel.value : ''))
    if (page.value === 'daily-writing') await dailyWriting.value?.refresh()
    if (page.value === 'events') events.value = await request<Event[]>('events')
    if (page.value === 'usage') usage.value = await request<Usage>('usage?days=' + days.value)
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) {
      ready.value = false
      await router.replace('/login')
    } else error.value = e instanceof Error ? e.message : '管理接口暂时不可用'
  } finally {
    if (ticket === requestSequence) loading.value = false
  }
}

async function login() {
  loading.value = true
  error.value = ''
  try {
    await request('login', {
      username: username.value.trim(),
      password: password.value,
      remember: remember.value,
    })
    password.value = ''
    ready.value = true
    await router.replace('/overview')
  } catch (e) {
    error.value = e instanceof Error ? e.message : '登录失败'
  } finally { loading.value = false }
}

async function logout() {
  try { await request('logout', {}) } catch { /* local logout still hides the dashboard */ }
  ready.value = false
  await router.replace('/login')
}

function unauthorized() {
  ready.value = false
  error.value = ''
  password.value = ''
  void router.replace('/login')
}

async function operation(action: string, user = '', persona = '', version?: number, task = '', channel?: string) {
  if ((['grant', 'revoke', 'enable', 'disable', 'rollback'].includes(action)) && !persona) {
    ElNotification.warning('请先选择人格')
    return
  }
  try {
    await ElMessageBox.confirm(action === 'restart_adapter' ? '确认请求此渠道断开并由守护进程恢复？' : '确认执行这项管理操作？', '确认操作', {
      confirmButtonText: '确认执行', cancelButtonText: '取消', type: 'warning',
    })
    const body = { action, user, persona, version, task, channel }
    const token = await request<{ confirmation: string }>('confirmation', body)
    await request('operations', { ...body, confirmation: token.confirmation })
    ElNotification.success('操作已保存')
    await load()
  } catch (e) {
    if (e instanceof Error) ElNotification.error(e.message)
  }
}

async function editEngine(persona: Persona) {
  const status = persona.conversation_engine
  enginePersona.value = persona
  engineDraft.value = status?.profile ? { ...status.profile } : {
    engine: status?.requested || 'legacy', pilot_only: true, temperature: null, top_p: null,
    max_tokens: null, prompt: '', world_info: true, dynamic_examples: true,
  }
  selectedPilot.value = ''
  engineUsers.value = []
  try {
    engineUsers.value = (await request<User[]>('users?state=allowed')).filter(user =>
      user.consent && (persona.visibility === 'public' || user.grants.includes(persona.id)))
  } catch (e) {
    if (e instanceof Error) ElNotification.error(e.message)
  }
}

async function engineWrite(body: object, description: string) {
  try {
    await ElMessageBox.confirm(description, '确认引擎设置', {
      confirmButtonText: '保存', cancelButtonText: '取消', type: 'warning',
    })
    engineBusy.value = true
    const { confirmation } = await request<{ confirmation: string }>('confirmation', body)
    await request('operations', { ...body, confirmation })
    ElNotification.success('已保存并记录审计')
    await load()
    if (enginePersona.value) {
      const current = personaRows.value.find(row => row.id === enginePersona.value?.id)
      if (current) await editEngine(current)
    }
  } catch (e) {
    if (e instanceof Error) ElNotification.error(e.message)
  } finally { engineBusy.value = false }
}

function editDelivery(persona: Persona) {
  deliveryPersona.value = persona
  deliveryDraft.value = { ...persona.reply_delivery }
}

async function saveDelivery() {
  const persona = deliveryPersona.value
  const draft = deliveryDraft.value
  if (!persona || !draft) return
  if ([draft.max_bubbles, draft.delay_min, draft.delay_max].some(x => !Number.isFinite(x)) || draft.delay_min > draft.delay_max) {
    ElNotification.warning('请填写有效的条数及发送间隔')
    return
  }
  try {
    await ElMessageBox.confirm('此更改将应用于之后的聊天。', '确认消息样式', {
      confirmButtonText: '保存', cancelButtonText: '取消',
    })
    deliveryBusy.value = true
    const body = { action: 'reply_delivery', persona: persona.id, reply_delivery: draft }
    const { confirmation } = await request<{ confirmation: string }>('confirmation', body)
    await request('operations', { ...body, confirmation })
    deliveryPersona.value = undefined
    ElNotification.success('消息样式已保存')
    await load()
  } catch (e) {
    if (e instanceof Error) ElNotification.error(e.message)
  } finally { deliveryBusy.value = false }
}

function saveEngine() {
  if (!enginePersona.value || !engineDraft.value) return
  const description = engineDraft.value.pilot_only ? '仅对已授权试用用户应用。' : '修改此人格后续对话的生效引擎。'
  return engineWrite({
    action: 'conversation_engine', persona: enginePersona.value.id, engine_profile: engineDraft.value,
  }, description)
}

function fallbackEngine(persona: Persona) {
  return engineWrite({ action: 'conversation_engine', persona: persona.id,
    engine_profile: { ...persona.conversation_engine?.profile, engine: 'legacy', pilot_only: false },
  }, '后续对话将立即使用 Legacy。')
}

function setPilot(enabled: boolean) {
  if (!enginePersona.value || !selectedPilot.value) return
  return engineWrite({ action: 'conversation_pilot', user: selectedPilot.value,
    persona: enginePersona.value.id, pilot: enabled,
  }, enabled ? '为该用户授权此人格的引擎试用。' : '移除该用户的引擎试用。')
}

async function versions(persona: string) {
  try {
    const result = await request<{ current: number; available: number[] }>('personas/' + encodeURIComponent(persona) + '/versions')
    await ElMessageBox.alert('已验证版本 v' + result.available.join('、v') + '。当前 v' + result.current, '配置版本')
  } catch (e) {
    if (e instanceof Error) ElNotification.error(e.message)
  }
}

async function rollback(persona: string) {
  try {
    const result: unknown = await ElMessageBox.prompt('输入服务端已审核的配置版本号', '回滚人格', {
      inputPattern: /^[1-9][0-9]{0,3}$/, inputErrorMessage: '请输入有效版本',
      confirmButtonText: '继续', cancelButtonText: '取消',
    })
    if (result && typeof result === 'object' && 'value' in result) await operation('rollback', '', persona, Number(result.value))
  } catch { /* The author closed the prompt. */ }
}

onMounted(async () => {
  try {
    await request('session')
    ready.value = true
    if (!titles[page.value]) await router.replace('/overview')
    else await load()
  } catch {
    await router.replace('/login')
  }
})
watch(() => route.name, () => { if (ready.value) void load() })
watch(days, () => { void load() })
watch(taskChannel, () => { void load() })
watch([channelFilter, stateFilter], () => { userOffset.value = 0; void load() })
</script>

<template>
  <main v-if="!ready" class="login">
    <form class="sheet login-card" @submit.prevent="login">
      <span class="logo">◒</span>
      <h1>大肥鱼管理台</h1>
      <label for="admin-username">用户名</label>
      <el-input id="admin-username" v-model="username" name="username" autocomplete="username" />
      <label for="admin-password">密码</label>
      <el-input id="admin-password" v-model="password" name="password" type="password" autocomplete="current-password" show-password />
      <el-checkbox v-model="remember">记住登录（30 天）</el-checkbox>
      <el-alert v-if="error" :title="error" type="error" :closable="false" />
      <el-button type="primary" native-type="submit" :loading="loading">登录</el-button>
    </form>
  </main>
  <div v-else class="layout">
    <aside class="sidebar">
      <RouterLink class="brand" to="/overview"><span class="logo">◒</span> 大肥鱼管理台</RouterLink>
      <nav>
        <RouterLink v-for="[key, title, icon] in nav" :key="key" :to="'/' + key">
          <span aria-hidden="true">{{ icon }}</span>{{ title }}
        </RouterLink>
      </nav>
      <button class="exit" @click="logout">退出登录</button>
    </aside>
    <main class="workspace" v-loading="loading">
      <header><div><h1>{{ titles[page] }}</h1></div><el-button v-if="page !== 'runtime'" @click="load">刷新</el-button></header>
      <el-alert v-if="error" :title="error" type="error" :closable="false" />
      <template v-if="page === 'overview' && overview">
        <section class="status-grid">
          <div class="sheet service"><div><strong>统一 Core</strong><small>SQLite V{{ overview.database }}</small></div><span class="dot" :class="{ on: overview.ready }"></span></div>
          <div v-for="key in ['ilink', 'qq']" :key="key" class="sheet service">
            <div><strong>{{ channels[key] }}</strong><small>{{ overview.channels[key]?.last ? time(overview.channels[key].last!) : '暂无心跳' }}</small></div>
            <span class="dot" :class="{ on: overview.channels[key]?.online }"></span>
          </div>
        </section>
        <section class="metric-grid">
          <article class="sheet metric"><small>用户总数</small><strong>{{ overview.users }}</strong><span>已审批 {{ overview.approved }}</span></article>
          <article class="sheet metric"><small>保留的消息任务</small><strong>{{ total }}</strong><span>已完成 {{ successful }}</span></article>
          <article class="sheet metric"><small>今日模型估算</small><strong>{{ money(overview.model.micros) }}</strong><span>{{ overview.model.requests }} 次 · P95 {{ overview.model_latency.p95 ?? '—' }}<template v-if="overview.model_latency.p95"> ms</template></span></article>
          <article class="sheet metric"><small>今日联网费用</small><strong>{{ money(overview.network.micros) }}</strong><span>{{ overview.network.requests }} 次尝试</span></article>
        </section>
        <section class="sheet details"><h2>消息状态</h2>
          <div v-if="!total" class="empty">暂无消息任务</div>
          <div v-for="row in overview.tasks" :key="row.join('-')" class="distribution">
            <span>{{ channels[row[0]] || row[0] }} · {{ states[row[1]] || row[1] }}</span>
            <el-progress :percentage="Math.round(row[2] / total * 100)" :show-text="false" />
            <strong>{{ row[2] }}</strong>
          </div>
        </section>
      </template>
      <section v-if="(page === 'overview' || page === 'channels') && overview" class="sheet details">
        <h2>{{ page === 'channels' ? '渠道状态' : '双渠道运行状态' }}</h2>
        <p v-if="overview.release">Core {{ overview.release }} · SQLite v{{ overview.database }}</p>
        <p v-if="overview.global_model_limits">跨渠道模型日预算 {{ overview.global_model_limits[0] || '不限' }} 次 · {{ overview.global_model_limits[1] || '不限' }} Token · {{ overview.global_model_limits[2] ? money(overview.global_model_limits[2]) : '不设金额阈值' }}</p>
        <el-table :data="channelRows">
          <el-table-column label="渠道" min-width="105"><template #default="{row}">{{ channels[row.channel] }}</template></el-table-column>
          <el-table-column label="连接" width="85"><template #default="{row}">{{ row.online ? '在线' : '离线' }}</template></el-table-column>
          <el-table-column label="在线账号 / 已绑定" min-width="135"><template #default="{row}">{{ row.accounts ?? '—' }} / {{ row.bindings ?? '—' }}</template></el-table-column>
          <el-table-column label="用户" min-width="65" prop="users" />
          <el-table-column label="今日任务 / 积压" min-width="130"><template #default="{row}">{{ row.today ?? '—' }} / {{ row.backlog ?? '—' }}</template></el-table-column>
          <el-table-column label="今日错误率" min-width="100"><template #default="{row}">{{ row.error_rate == null ? '—' : (100 * row.error_rate).toFixed(1) + '%' }}</template></el-table-column>
          <el-table-column label="今日模型估算" min-width="115"><template #default="{row}">{{ row.model ? money(row.model.micros) : '—' }}</template></el-table-column>
          <el-table-column v-if="page === 'channels'" label="最近心跳" min-width="120"><template #default="{row}">{{ row.heartbeat ? time(row.heartbeat) : '—' }}</template></el-table-column>
          <el-table-column v-if="page === 'channels'" label="最近错误" min-width="115"><template #default="{row}">{{ adapterErrors[row.error] || '—' }}</template></el-table-column>
          <el-table-column v-if="page === 'channels'" label="Adapter 版本" min-width="125" prop="version" show-overflow-tooltip />
          <el-table-column v-if="page === 'channels'" label="操作" width="110"><template #default="{row}">
            <el-button link :disabled="!row.can_restart" @click="operation('restart_adapter', '', '', undefined, '', row.channel)">请求恢复</el-button>
          </template></el-table-column>
        </el-table>
      </section>
      <section v-if="page === 'users'" class="sheet details">
        <div class="filters">
          <el-select v-model="channelFilter" aria-label="筛选渠道" data-testid="user-channel-filter" class="filter">
            <el-option label="全部渠道" value="" /><el-option label="QQ" value="qq" /><el-option label="微信 iLink" value="ilink" /><el-option label="未标记" value="unknown" />
          </el-select>
          <el-select v-model="stateFilter" aria-label="筛选账号状态" class="filter">
            <el-option label="全部状态" value="" /><el-option label="待审批" value="pending" /><el-option label="已批准" value="allowed" /><el-option label="已封禁" value="blocked" />
          </el-select>
          <el-select v-model="grantPersona" placeholder="选择私有人格" aria-label="授权人格" class="filter">
            <el-option v-for="p in personaRows.filter(p => p.visibility === 'private')" :key="p.id" :label="p.name" :value="p.id" />
          </el-select>
        </div>
        <el-table :data="userRows" empty-text="暂无用户">
          <el-table-column label="脱敏身份" prop="id" min-width="210" />
          <el-table-column label="渠道" width="100"><template #default="{row}">{{ channels[row.channel] }}</template></el-table-column>
          <el-table-column label="状态" width="100"><template #default="{row}">{{ row.admin ? '管理员' : states[row.state] }}</template></el-table-column>
          <el-table-column label="存储同意" width="105"><template #default="{row}">{{ row.consent ? '已同意' : '待同意' }}</template></el-table-column>
          <el-table-column label="已授权" min-width="115"><template #default="{row}">{{ row.grants.join('、') || '无' }}</template></el-table-column>
          <el-table-column label="操作" min-width="200"><template #default="{row}">
            <el-button v-if="!row.admin && row.state === 'pending'" link @click="operation('allow', row.id)">批准</el-button>
            <el-button v-if="!row.admin && row.state === 'blocked'" link @click="operation('unblock', row.id)">解除封禁</el-button>
            <el-button v-else-if="!row.admin" type="danger" link @click="operation('block', row.id)">封禁</el-button>
            <el-button link @click="operation('grant', row.id, grantPersona)">授权</el-button>
            <el-button link @click="operation('revoke', row.id, grantPersona)">撤销</el-button>
          </template></el-table-column>
        </el-table>
        <div class="pager">
          <el-button :disabled="userOffset === 0" @click="userOffset -= 50; load()">上一页</el-button>
          <el-button :disabled="userRows.length < 50" @click="userOffset += 50; load()">下一页</el-button>
        </div>
      </section>
      <section v-if="page === 'personas'" class="sheet details">
        <div class="filters"><el-button @click="operation('validate')">校验暂存配置</el-button><el-button @click="operation('reload')">重新加载配置</el-button></div>
        <el-table :data="personaRows" empty-text="暂无人格">
          <el-table-column prop="name" label="名称" min-width="150" /><el-table-column prop="id" label="人格 ID" min-width="145" />
          <el-table-column label="版本" width="90"><template #default="{row}">v{{ row.version }}</template></el-table-column>
          <el-table-column label="访问" width="100"><template #default="{row}">{{ row.visibility === 'public' ? '公开' : '私有' }}</template></el-table-column>
          <el-table-column prop="granted" label="授权人数" width="110" />
          <el-table-column label="状态" width="100"><template #default="{row}">{{ row.enabled ? '已启用' : '已停用' }}</template></el-table-column>
          <el-table-column label="引擎" min-width="155"><template #default="{row}">
            {{ engineName(row.conversation_engine?.effective || 'legacy') }}
            <small v-if="row.conversation_engine?.profile?.pilot_only"> · {{ row.engine_pilots }} 人试用</small>
            <small v-if="errorCount(row)"> · {{ errorCount(row) }} 次错误</small>
            <div v-if="row.conversation_engine?.health" class="engine-version">
              原生运行时 {{ engineHealth(row.conversation_engine.health.state) }}
            </div>
            <div v-if="row.skill_version" class="engine-version">{{ row.skill_version }}</div>
            <div v-if="lastEngine(row)" class="engine-version">
              最近生成 {{ engineName(lastEngine(row)?.engine || 'legacy') }} / v{{ lastEngine(row)?.persona }}
              / {{ lastEngine(row)?.model || row.model_configured }}
            </div>
            <div v-else-if="row.model_configured" class="engine-version">配置模型 {{ row.model_configured }}</div>
          </template></el-table-column>
          <el-table-column label="操作" min-width="155"><template #default="{row}">
            <el-button v-if="row.id !== 'default'" link @click="operation(row.enabled ? 'disable' : 'enable', '', row.id)">{{ row.enabled ? '停用' : '启用' }}</el-button>
            <el-button v-if="row.id !== 'default'" link @click="editEngine(row)">引擎设置</el-button>
            <el-button v-if="row.id !== 'default'" link @click="editDelivery(row)">消息样式</el-button>
            <el-button v-if="row.conversation_engine?.requested !== 'legacy' && row.id !== 'default'" link type="danger" @click="fallbackEngine(row)">恢复 Legacy</el-button>
            <el-button link @click="versions(row.id)">版本</el-button>
            <el-button v-if="row.id !== 'default'" link @click="rollback(row.id)">回滚</el-button>
          </template></el-table-column>
        </el-table>
      </section>
      <el-dialog :model-value="enginePanel" @close="enginePersona = undefined; engineDraft = undefined"
        :title="enginePersona ? enginePersona.name + ' 引擎设置' : '引擎设置'" width="min(94vw, 560px)">
        <el-form v-if="engineDraft && enginePersona" label-position="top">
          <el-form-item label="后续对话引擎">
            <el-select v-model="engineDraft.engine" data-testid="engine-choice" aria-label="后续对话引擎">
              <el-option v-for="engine in enginePersona.conversation_engine.available" :key="engine" :label="engineName(engine)" :value="engine" />
            </el-select>
          </el-form-item>
          <el-checkbox v-model="engineDraft.pilot_only">仅限试用用户</el-checkbox>
          <div class="engine-fields">
            <el-form-item label="Temperature"><el-input-number v-model="engineDraft.temperature" :min="0" :max="2" :step="0.1" /></el-form-item>
            <el-form-item label="Top P"><el-input-number v-model="engineDraft.top_p" :min="0.01" :max="1" :step="0.05" /></el-form-item>
            <el-form-item label="输出 Token 上限"><el-input-number v-model="engineDraft.max_tokens" :min="32" :max="8000" :step="32" /></el-form-item>
          </div>
          <el-form-item label="Author’s Note">
            <el-input v-model="engineDraft.prompt" type="textarea" :maxlength="800" :rows="3" placeholder="仅填角色可见的表达指导" />
          </el-form-item>
          <el-checkbox v-model="engineDraft.world_info">启用角色世界书</el-checkbox>
          <el-checkbox v-model="engineDraft.dynamic_examples">检索动态表达示例</el-checkbox>
          <el-form-item label="试用用户">
            <el-select v-model="selectedPilot" data-testid="engine-pilot" filterable aria-label="试用用户">
              <el-option v-for="user in engineUsers" :key="user.id" :value="user.id"
                :label="user.id + (user.engine_pilots?.includes(enginePersona.id) ? '（试用中）' : '')" />
            </el-select>
          </el-form-item>
          <el-button :disabled="!selectedPilot" @click="setPilot(true)">授权试用</el-button>
          <el-button :disabled="!selectedPilot" @click="setPilot(false)">撤销试用</el-button>
        </el-form>
        <template #footer><el-button type="primary" :loading="engineBusy" @click="saveEngine">保存引擎设置</el-button></template>
      </el-dialog>
      <el-dialog :model-value="Boolean(deliveryPersona)" @close="deliveryPersona = undefined"
        :title="deliveryPersona ? deliveryPersona.name + ' 消息样式' : '消息样式'" width="min(94vw, 520px)">
        <el-form v-if="deliveryDraft" label-position="top">
          <el-form-item label="消息布局">
            <el-select v-model="deliveryDraft.layout" aria-label="消息布局">
              <el-option label="单条优先" value="single" /><el-option label="自然段落" value="natural" />
              <el-option label="自然短句" value="sentence" />
            </el-select>
          </el-form-item>
          <div class="engine-fields">
            <el-form-item label="最多消息数"><el-input-number v-model="deliveryDraft.max_bubbles" :min="1" :max="5" :step="1" /></el-form-item>
            <el-form-item label="最短间隔（秒）"><el-input-number v-model="deliveryDraft.delay_min" :min="0" :max="5" :step="0.1" /></el-form-item>
            <el-form-item label="最长间隔（秒）"><el-input-number v-model="deliveryDraft.delay_max" :min="0" :max="5" :step="0.1" /></el-form-item>
          </div>
          <el-form-item label="日常回复长度">
            <el-select v-model="deliveryDraft.length" aria-label="日常回复长度">
              <el-option label="按内容调整" value="adaptive" /><el-option label="简短优先" value="brief" />
              <el-option label="允许展开" value="detailed" />
            </el-select>
          </el-form-item>
        </el-form>
        <template #footer><el-button type="primary" :loading="deliveryBusy" @click="saveDelivery">保存消息样式</el-button></template>
      </el-dialog>
      <section v-if="page === 'tasks'" class="sheet details">
        <div class="filters"><el-select v-model="taskChannel" aria-label="任务渠道" class="filter">
          <el-option label="全部渠道" value="" /><el-option label="微信 iLink" value="ilink" /><el-option label="QQ" value="qq" />
        </el-select></div>
        <el-table :data="taskRows" empty-text="暂无消息任务">
          <el-table-column prop="id" label="任务 ID" min-width="145" show-overflow-tooltip />
          <el-table-column prop="batch" label="批次" min-width="120" show-overflow-tooltip />
          <el-table-column prop="user" label="脱敏身份" min-width="115" show-overflow-tooltip />
          <el-table-column label="渠道" width="90"><template #default="{row}">{{ channels[row.channel] }}</template></el-table-column>
          <el-table-column label="状态" width="110"><template #default="{row}">{{ states[row.phase] }}</template></el-table-column>
          <el-table-column label="创建" width="120"><template #default="{row}">{{ time(row.created) }}</template></el-table-column>
          <el-table-column prop="attempts" label="尝试" width="75" />
          <el-table-column label="平台分片回执" min-width="150"><template #default="{row}">{{ row.receipts.map((s: string, i: number) => (i + 1) + ' ' + (states[s] || s)).join('、') || '—' }}</template></el-table-column>
          <el-table-column label="操作" width="100"><template #default="{row}"><el-button v-if="row.phase === 'received'" link type="danger" @click="operation('cancel', '', '', undefined, row.id, row.channel)">取消</el-button></template></el-table-column>
        </el-table>
      </section>
      <div v-if="page === 'usage'" class="filters">
        <el-select v-model="days" aria-label="费用统计周期" class="filter"><el-option label="今天" value="1" /><el-option label="近 7 天" value="7" /><el-option label="近 30 天" value="30" /></el-select>
      </div>
      <section v-if="page === 'usage' && overview && usage" class="metric-grid">
        <article class="sheet metric"><small>模型 Token</small><strong>{{ usage.tokens }}</strong><span>含未结算预留</span></article>
        <article class="sheet metric"><small>模型估算</small><strong>{{ money(usage.micros) }}</strong><span>{{ usage.requests }} 次请求</span></article>
        <article class="sheet metric"><small>联网费用</small><strong>{{ money(usage.network_micros) }}</strong><span>{{ usage.network_requests }} 次尝试</span></article>
        <article class="sheet metric"><small>记忆记录</small><strong>{{ overview.counts.memory_items }}</strong><span>待重试归档 {{ overview.counts.archive_retry }}</span></article>
        <article class="sheet metric"><small>质量反馈</small><strong>{{ overview.counts.quality_feedback }}</strong></article>
      </section>
      <section v-if="page === 'usage' && usage" class="sheet details">
        <h2>累计已记账 Token</h2>
        <p>输入 {{ usage.recorded_tokens.input }} · 输出 {{ usage.recorded_tokens.output }}</p>
        <h2>按可归属渠道</h2>
        <el-table :data="usage.channels" empty-text="暂无渠道费用">
          <el-table-column label="渠道"><template #default="{row}">{{ channels[row.channel] }}</template></el-table-column>
          <el-table-column label="模型估算"><template #default="{row}">{{ money(row.model_micros) }}</template></el-table-column>
          <el-table-column label="未结算预留"><template #default="{row}">{{ row.reserved_micros == null ? '—' : money(row.reserved_micros) }}</template></el-table-column>
          <el-table-column label="供应商账单"><template #default="{row}">{{ row.billed_micros == null ? '未接入' : money(row.billed_micros) }}</template></el-table-column>
          <el-table-column label="联网计数估算"><template #default="{row}">{{ money(row.web_micros) }}</template></el-table-column>
        </el-table>
        <h2 v-if="usage.personas">人格用量</h2>
        <el-table v-if="usage.personas" :data="usage.personas" empty-text="暂无可归属人格用量">
          <el-table-column label="渠道"><template #default="{row}">{{ channels[row.channel] }}</template></el-table-column>
          <el-table-column prop="persona" label="人格" />
          <el-table-column prop="requests" label="请求" />
          <el-table-column prop="input" label="输入 Token" />
          <el-table-column prop="output" label="输出 Token" />
          <el-table-column label="已返回用量估算"><template #default="{row}">{{ money(row.estimated_micros) }}</template></el-table-column>
          <el-table-column label="预留"><template #default="{row}">{{ money(row.reserved_micros) }}</template></el-table-column>
        </el-table>
        <h2 class="usage-heading">用户费用</h2>
        <el-table :data="usage.users" empty-text="暂无用户费用">
          <el-table-column prop="id" label="脱敏身份" min-width="195" />
          <el-table-column prop="requests" label="模型请求" />
          <el-table-column label="模型估算"><template #default="{row}">{{ money(row.model_micros) }}</template></el-table-column>
          <el-table-column label="联网计数估算"><template #default="{row}">{{ money(row.web_micros) }}</template></el-table-column>
        </el-table>
      </section>
      <ModelPanel v-if="page === 'models'" />
      <DailyWritingPanel v-if="page === 'daily-writing'" ref="dailyWriting" />
      <RuntimePanel v-if="page === 'runtime'" @unauthorized="unauthorized" />
      <QualityPanel v-if="page === 'quality'" />
      <section v-if="page === 'events'" class="sheet details">
        <el-table :data="events" empty-text="暂无管理事件">
          <el-table-column prop="action" label="操作" /><el-table-column prop="target" label="脱敏对象" />
          <el-table-column label="结果"><template #default="{row}">{{ row.ok ? '成功' : '失败' }}</template></el-table-column>
          <el-table-column label="时间"><template #default="{row}">{{ time(row.created) }}</template></el-table-column>
        </el-table>
      </section>
    </main>
  </div>
</template>
