<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessageBox, ElNotification } from 'element-plus'
import { request } from './api'

type Profile = {
  provider: 'kimi' | 'deepseek'
  configured_model: string
  actual_model: string | null
  configured: boolean
  key_configured: boolean
  timeout: number
  reasoning_modes: string[]
  reasoning_effort: string | null
  rates: { input: number; output: number; cached: number | null; write: number } | null
  catalog_verified: boolean
  budget_ready: boolean
  today_usage: { requests: number; input: number; output: number; estimated_micros: number; reserved_micros: number } | null
}

const state = ref<{ active: string; profiles: Profile[]; can_probe: boolean; can_switch: boolean }>()
const busy = ref(false)
const formatPrice = (value: number | null | undefined) => value == null ? '—' : '$' + (value / 1_000_000)
const labels = { kimi: 'Kimi', deepseek: 'DeepSeek' }

async function load() {
  try { state.value = await request('models') }
  catch (error) { if (error instanceof Error) ElNotification.error(error.message) }
}

async function apply(action: 'model_probe' | 'model_switch', provider: Profile['provider']) {
  try {
    await ElMessageBox.confirm(
      action === 'model_probe' ? `向 ${labels[provider]} 查询模型目录？` : `微信和 QQ 同步使用 ${labels[provider]}？`,
      action === 'model_probe' ? '验证连接' : '确认切换',
      { confirmButtonText: '确认', cancelButtonText: '取消' },
    )
    busy.value = true
    const body = { action, model_provider: provider }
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
      <span>当前供应商 {{ state.active }}</span>
      <el-button @click="load">刷新</el-button>
      <router-link to="/usage">查看用量与费用</router-link>
    </div>
    <el-table :data="state.profiles" style="width: 100%">
      <el-table-column prop="provider" label="供应商" min-width="110" />
      <el-table-column label="模型" min-width="190">
        <template #default="{ row }">
          {{ row.configured_model }}<br>实际 {{ row.actual_model || '待真实响应' }}
        </template>
      </el-table-column>
      <el-table-column label="配置" min-width="174">
        <template #default="{ row }">
          密钥{{ row.key_configured ? '已配置' : '未填写' }} · {{ row.timeout }} 秒<br>
          思考 {{ row.reasoning_effort || '待配置' }}
          <span v-if="row.reasoning_modes.length">（{{ row.reasoning_modes.join('、') }}）</span>
        </template>
      </el-table-column>
      <el-table-column label="美元 / 百万 Token" min-width="195">
        <template #default="{ row }">
          输入 {{ formatPrice(row.rates?.input) }} · 输出 {{ formatPrice(row.rates?.output) }}<br>
          命中 {{ formatPrice(row.rates?.cached) }} · 写入 {{ formatPrice(row.rates?.write || null) }}
        </template>
      </el-table-column>
      <el-table-column label="今日模型用量" min-width="180">
        <template #default="{ row }">
          <template v-if="row.today_usage">
            {{ row.today_usage.requests }} 次 · {{ row.today_usage.input }} 入 / {{ row.today_usage.output }} 出<br>
            估算 {{ formatPrice(row.today_usage.estimated_micros) }} · 预留 {{ formatPrice(row.today_usage.reserved_micros) }}
          </template>
          <span v-else>—</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" min-width="220">
        <template #default="{ row }">
          <el-button size="small" :disabled="!state.can_probe || !row.configured || busy" @click="apply('model_probe', row.provider)">
            {{ row.catalog_verified ? '重新验证' : '测试连接' }}
          </el-button>
          <el-button size="small" :disabled="!state.can_switch || !row.configured || !row.budget_ready || state.active === row.provider || (row.provider === 'kimi' && !row.catalog_verified) || busy" @click="apply('model_switch', row.provider)">
            {{ row.provider === 'deepseek' ? '回退到 DeepSeek' : '切换到 Kimi' }}
          </el-button>
        </template>
      </el-table-column>
    </el-table>
  </section>
</template>
