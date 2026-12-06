<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ElMessageBox, ElNotification } from 'element-plus'
import { request } from './api'

interface Run {
  status: string; stop_reason: string; model_calls: number; tool_calls: number;
  elapsed_ms: number; error?: string | null
}
interface Service {
  active: string; legacy: boolean;
  pi: { available: boolean; active: boolean; running: boolean; pid?: number | null;
    restarts: number; last_error?: string | null; recent: Run[] }
}
interface State { active: string; legacy: boolean; services: Record<string, Service> }

const state = ref<State>()
const busy = ref(false)
const error = ref('')

async function load() {
  try {
    state.value = await request<State>('runtime')
    error.value = ''
  } catch (e) {
    error.value = e instanceof Error ? e.message : 'Runtime 状态暂不可用'
  }
}

async function apply(target: 'legacy' | 'pi') {
  if (!state.value) return
  const label = target === 'pi' ? 'Pi' : 'Legacy'
  try {
    await ElMessageBox.confirm(
      `确认将全部渠道切换到 ${label} Runtime？普通聊天仍由人格引擎完成。`,
      '切换 Runtime', { confirmButtonText: '确认切换', cancelButtonText: '取消', type: 'warning' },
    )
    busy.value = true
    const body = { action: 'runtime_switch', runtime: target }
    const token = await request<{ confirmation: string }>('confirmation', body)
    await request('operations', { ...body, confirmation: token.confirmation })
    ElNotification.success(`已切换到 ${label} Runtime`)
    await load()
  } catch (e) {
    if (e !== 'cancel') error.value = e instanceof Error ? e.message : '切换失败'
  } finally { busy.value = false }
}

onMounted(load)
</script>

<template>
  <section class="runtime-panel">
    <div class="sheet runtime-head">
      <div>
        <small>当前 Runtime</small>
        <h2>{{ state?.active === 'pi' ? 'Pi Agent Core' : 'Legacy Runtime' }}</h2>
        <p>普通闲聊不进入 Agent；需工具时由 Runtime 规划，最终回复仍由 SillyTavern / Legacy 人格引擎完成。</p>
      </div>
      <div class="runtime-actions">
        <el-button size="small" :disabled="busy || state?.active === 'legacy'" @click="apply('legacy')">回退 Legacy</el-button>
        <el-button size="small" type="primary" :disabled="busy || state?.active === 'pi' || !Object.values(state?.services || {}).every(s => s.pi.available)" @click="apply('pi')">切换到 Pi</el-button>
      </div>
    </div>

    <el-alert v-if="error" :title="error" type="error" :closable="false" />
    <div class="runtime-grid">
      <article v-for="(service, name) in state?.services || {}" :key="name" class="sheet runtime-card">
        <h3>{{ name === 'qq' ? 'QQ' : name === 'ilink' ? '微信 iLink' : name }}</h3>
        <p><strong>{{ service.active }}</strong></p>
        <p>Pi SDK 可用：{{ service.pi.available ? '是' : '否' }}</p>
        <p>Worker：{{ service.pi.running ? '运行中' : '未运行' }}<template v-if="service.pi.pid"> · PID {{ service.pi.pid }}</template></p>
        <p>重启次数：{{ service.pi.restarts }}<template v-if="service.pi.last_error"> · {{ service.pi.last_error }}</template></p>
        <el-table v-if="service.pi.recent?.length" :data="service.pi.recent.slice(0, 6)" size="small">
          <el-table-column prop="status" label="状态" width="80" />
          <el-table-column prop="model_calls" label="模型" width="60" />
          <el-table-column prop="tool_calls" label="工具" width="60" />
          <el-table-column prop="elapsed_ms" label="耗时 ms" width="95" />
        </el-table>
        <p v-else class="muted">暂无 Pi 运行记录</p>
      </article>
    </div>
  </section>
</template>
