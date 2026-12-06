<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessageBox, ElNotification } from 'element-plus'
import { request } from './api'

type Profile = {
  provider_id: string
  profile_id: string
  adapter_type: string
  display_name: string
  configured_model: string
  actual_model: string | null
  configured: boolean
  key_configured: boolean
  timeout: number
  reasoning_modes: string[]
  reasoning_effort: string | null
  rates: { input: number; output: number; cached: number | null; write: number | null } | null
  capabilities: (Record<string, boolean | number | null> & { context_window?: number | null; max_output_tokens?: number | null }) | null
  catalog_verified: boolean
  requires_probe: boolean
  budget_ready: boolean
  today_usage: { requests: number; input: number; output: number; estimated_micros: number; reserved_micros: number; reasoning: number; cached: number; cache_write: number } | null
}

const state = ref<{ active: string; previous: string | null; profiles: Profile[]; can_probe: boolean; can_switch: boolean }>()
const busy = ref(false)
const formatPrice = (value: number | null | undefined) => value == null ? '—' : '$' + (value / 1_000_000)
const labels: Record<string, string> = {
  json_mode: 'JSON mode', json_schema: 'JSON Schema', function_calling: '工具',
  streaming: '流式', reasoning: '推理', temperature: 'Temperature', top_p: 'Top-p',
  cache_usage: '缓存计量', model_catalog: '目录', native_web_search: '原生搜索',
}
const enabledCapabilities = (row: Profile) => Object.entries(labels)
  .filter(([key]) => row.capabilities?.[key] === true)
  .map(([, label]) => label)
  .join(' · ')

async function load() {
  try { state.value = await request('models') }
  catch (error) { if (error instanceof Error) ElNotification.error(error.message) }
}

async function apply(action: 'model_probe' | 'model_switch' | 'model_rollback', profile: Profile) {
  try {
    await ElMessageBox.confirm(
      action === 'model_probe'
        ? `向 ${profile.display_name} 查询模型目录？`
        : `微信和 QQ 同步使用 ${profile.display_name}？（${profile.configured_model}）`,
      action === 'model_probe' ? '验证连接' : '确认切换',
      { confirmButtonText: '确认', cancelButtonText: '取消' },
    )
    busy.value = true
    const body = { action, model_profile: profile.profile_id }
    const { confirmation } = await request<{ confirmation: string }>('confirmation', body)
    await request('operations', { ...body, confirmation })
    ElNotification.success(action === 'model_probe' ? '模型目录已验证' : '双渠道模型已切换')
    await load()
  } catch (error) {
    if (error instanceof Error) ElNotification.error(error.message)
  } finally { busy.value = false }
}

onMounted(load)
</script>

<template>
  <section v-if="state" class="sheet details" v-loading="busy">
    <div class="filters">
      <span>当前模型配置 {{ state.active }}</span>
      <el-button @click="load">刷新</el-button>
      <router-link to="/usage">查看用量与费用</router-link>
    </div>
    <el-table :data="state.profiles" style="width: 100%">
      <el-table-column label="供应商" min-width="155">
        <template #default="{ row }">
          {{ row.display_name }}<br>{{ row.provider_id }} · {{ row.adapter_type }}
        </template>
      </el-table-column>
      <el-table-column label="模型" min-width="190">
        <template #default="{ row }">
          {{ row.configured_model }} · {{ row.profile_id }}<br>实际 {{ row.actual_model || '待真实响应' }}
        </template>
      </el-table-column>
      <el-table-column label="配置" min-width="174">
        <template #default="{ row }">
          密钥{{ row.key_configured ? '已配置' : '未填写' }} · {{ row.timeout }} 秒<br>
          思考 {{ row.reasoning_effort || '待配置' }}
          <span v-if="row.reasoning_modes.length">（{{ row.reasoning_modes.join('、') }}）</span>
          <div v-if="row.configured">
            {{ row.catalog_verified ? '目录已验证' : row.capabilities?.model_catalog ? '目录未验证' : '无模型目录' }}
          </div>
        </template>
      </el-table-column>
      <el-table-column label="能力" min-width="205">
        <template #default="{ row }">
          {{ enabledCapabilities(row) || '待配置' }}
          <div>上下文 {{ row.capabilities?.context_window ?? '—' }} · 输出 {{ row.capabilities?.max_output_tokens ?? '—' }}</div>
        </template>
      </el-table-column>
      <el-table-column label="美元 / 百万 Token" min-width="195">
        <template #default="{ row }">
          输入 {{ formatPrice(row.rates?.input) }} · 输出 {{ formatPrice(row.rates?.output) }}<br>
          命中 {{ formatPrice(row.rates?.cached) }} · 写入 {{ formatPrice(row.rates?.write) }}
        </template>
      </el-table-column>
      <el-table-column label="今日模型用量" min-width="180">
        <template #default="{ row }">
          <template v-if="row.today_usage">
            {{ row.today_usage.requests }} 次 · {{ row.today_usage.input }} 入 / {{ row.today_usage.output }} 出<br>
            推理 {{ row.today_usage.reasoning }} · 缓存读 {{ row.today_usage.cached }} / 写 {{ row.today_usage.cache_write }}<br>
            估算 {{ formatPrice(row.today_usage.estimated_micros) }} · 预留 {{ formatPrice(row.today_usage.reserved_micros) }}
          </template>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" min-width="220">
        <template #default="{ row }">
          <el-button size="small" :disabled="!state.can_probe || !row.configured || !row.capabilities?.model_catalog || busy" @click="apply('model_probe', row)">
            {{ row.catalog_verified ? '重新验证' : '测试连接' }}
          </el-button>
          <el-button size="small" :disabled="!state.can_switch || !row.configured || !row.budget_ready || state.active === row.profile_id || (row.requires_probe && !row.catalog_verified) || busy" @click="apply('model_switch', row)">
            切换到 {{ row.display_name }}
          </el-button>
          <el-button v-if="state.previous === row.profile_id" size="small"
            :disabled="!state.can_switch || !row.budget_ready || busy" @click="apply('model_rollback', row)">
            回退到 {{ row.display_name }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>
  </section>
</template>
