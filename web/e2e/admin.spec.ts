import { test, expect, type APIRequestContext } from '@playwright/test'
import { spawn } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'

const adminUser = 'uiadmin'
const adminPassword = 'PlaywrightAdminPassword2026'
const realOrigin = 'http://127.0.0.1:18735'
const channelAuth = { Authorization: 'Bearer ' + 'q'.repeat(48) }
const e2eAccount = 'e2e-account'
const e2eSender = 'e2e-sender'

type TaskView = { id: string; state: string; reply_ready: boolean }

async function waitForReply(request: APIRequestContext, id: string): Promise<TaskView> {
  const deadline = Date.now() + 20_000
  while (Date.now() < deadline) {
    const response = await request.get(`/v2/tasks/${id}`, { headers: channelAuth })
    expect(response.ok()).toBeTruthy()
    const view = (await response.json()) as TaskView
    if (view.reply_ready) return view
    if (view.state !== 'pending') throw new Error(`task ${id} left pending without a reply`)
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error(`task ${id} did not become ready`)
}

async function waitForCompletion(request: APIRequestContext, id: string): Promise<void> {
  const deadline = Date.now() + 20_000
  while (Date.now() < deadline) {
    const response = await request.get(`/v2/tasks/${id}`, { headers: channelAuth })
    expect(response.ok()).toBeTruthy()
    const view = (await response.json()) as TaskView
    if (view.state !== 'pending') return
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error(`task ${id} did not complete`)
}

async function claimAndReceipt(request: APIRequestContext, id: string): Promise<void> {
  const claim = await request.post(`/v2/tasks/${id}/reply`, { headers: channelAuth })
  if (claim.status() === 204) return
  expect(claim.status()).toBe(200)
  const reply = (await claim.json()) as { id: string }
  const receipt = await request.post(`/v2/tasks/${id}/receipt`, {
    headers: channelAuth,
    data: { reply_id: reply.id, outcome: 'accepted' },
  })
  expect(receipt.status()).toBe(204)
}

// Mocked frontend contract: every admin API used by this case is intercepted.
test('模型页验证目录、确认双端切换并显示用量', async ({ page }) => {
  let active = 'deepseek'
  let catalog = false
  await page.route('**/v2/admin/session', async route => {
    await route.fulfill({ json: { csrf: 'synthetic-model-panel-session' } })
  })
  await page.route('**/v2/admin/overview', async route => {
    await route.fulfill({ json: { ready: true, tasks: [], channels: {}, scope: 'dual' } })
  })
  await page.route('**/v2/admin/models', async route => {
    await route.fulfill({ json: { active, can_probe: true, can_switch: true, profiles: [{
      provider_id: 'kimi', adapter_type: 'kimi', profile_id: 'kimi', display_name: 'Kimi', requires_probe: true, capabilities: { model_catalog: true }, configured_model: 'kimi-k3.1-pro', actual_model: null, configured: true,
      key_configured: true, timeout: 90, reasoning_modes: ['low', 'high', 'max'], reasoning_effort: 'low',
      rates: { input: 2_000_000, output: 10_000_000, cached: 200_000, write: 2_000_000 },
      catalog_verified: catalog, budget_ready: true,
      today_usage: { requests: 3, input: 100, output: 20, estimated_micros: 600, reserved_micros: 0 },
    }] } })
  })
  await page.route('**/v2/admin/confirmation', async route => {
    const body = route.request().postDataJSON()
    expect(body.model_profile).toBe('kimi')
    expect(route.request().headers()['x-csrf-token']).toBeTruthy()
    await route.fulfill({ json: { confirmation: body.action } })
  })
  await page.route('**/v2/admin/operations', async route => {
    const body = route.request().postDataJSON()
    expect(body.confirmation).toBe(body.action)
    if (body.action === 'model_probe') catalog = true
    else active = 'kimi'
    await route.fulfill({ json: { ok: true, active } })
  })
  await page.goto('/admin/#/models')
  await expect(page.getByText('当前模型配置 deepseek')).toBeVisible()
  await expect(page.getByText('3 次 · 100 入 / 20 出')).toBeVisible()
  await expect(page.getByRole('button', { name: '切换到 Kimi' })).toBeDisabled()
  await page.getByRole('button', { name: '测试连接' }).click()
  await page.getByRole('button', { name: '确认', exact: true }).click()
  await page.getByRole('button', { name: '切换到 Kimi' }).click()
  await expect(page.getByText('微信和 QQ 同步使用 Kimi？（kimi-k3.1-pro）')).toBeVisible()
  await page.getByRole('button', { name: '确认', exact: true }).click()
  await expect(page.getByText('当前模型配置 kimi')).toBeVisible()
})

// The cases below run against the real start_candidate backend on :18734;
// the final case boots an isolated real candidate on :18735.
test('管理台真实登录、审批、脱敏审计与退出', async ({ page, request }, info) => {
  expect((await request.get('/v2/admin/overview')).status()).toBe(401)
  expect((await request.get('/v2/admin/overview', {
    headers: { Authorization: 'Bearer ' + 'q'.repeat(48) },
  })).status()).toBe(401)
  await page.goto('/admin/')
  await page.getByLabel('用户名').fill(adminUser)
  await page.getByLabel('密码').fill('wrong-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByText('用户名或密码错误', { exact: true })).toBeVisible()
  await page.getByLabel('密码').fill(adminPassword)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '运行总览' })).toBeVisible()
  await expect(page.getByText('暂无消息任务')).toBeVisible()
  await page.screenshot({ path: process.env.BFF_SCREENSHOT || info.outputPath('overview.png') })
  await page.getByRole('link', { name: '用户管理' }).click()
  await page.getByRole('button', { name: '批准', exact: true }).click()
  await page.getByRole('button', { name: '确认执行', exact: true }).click()
  await expect(page.getByText('操作已保存')).toBeVisible()
  await expect(page.getByRole('cell', { name: '已批准', exact: true })).toHaveCount(2)
  await expect(page.getByRole('cell', { name: '待同意', exact: true })).toBeVisible()
  await page.getByRole('link', { name: '操作日志' }).click()
  await expect(page.getByRole('cell', { name: 'allow', exact: true })).toBeVisible()
  await page.getByRole('link', { name: '人格管理' }).click()
  await page.getByRole('row').filter({ hasText: 'default' }).getByRole('button', { name: '版本', exact: true }).click()
  await expect(page.getByText('已验证版本 v1。当前 v1')).toBeVisible()
  await page.locator('.el-message-box__btns .el-button--primary').click()
  await page.getByRole('link', { name: '费用与记忆' }).click()
  await expect(page.getByText('累计已记账 Token')).toBeVisible()
  await page.route('**/v2/admin/overview', async route => {
    await route.fulfill({ status: 503, json: { detail: '合成服务暂不可用' } })
  })
  await page.getByRole('button', { name: '刷新' }).click()
  await expect(page.getByText('合成服务暂不可用')).toBeVisible()
  await page.unroute('**/v2/admin/overview')
  await page.getByRole('button', { name: '退出登录' }).click()
  await expect(page.getByRole('button', { name: '登录', exact: true })).toBeVisible()
})


test('人格引擎试用配置、审计与一键回退', async ({ page, request }) => {
  await page.goto('/admin/')
  await page.getByLabel('用户名').fill(adminUser)
  await page.getByLabel('密码').fill(adminPassword)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('link', { name: '人格管理' }).click()
  const row = page.getByRole('row').filter({ hasText: 'ace_taffy' })
  await row.getByRole('button', { name: '引擎设置' }).click()
  const settings = page.getByRole('dialog', { name: /^TAFFY.*引擎设置$/ })
  await expect(settings).toBeVisible()
  await settings.getByTestId('engine-choice').click()
  await page.getByRole('option', { name: 'SillyTavern', exact: true }).click()
  await expect(settings.getByRole('checkbox', { name: '仅限试用用户' })).toBeChecked()
  await settings.getByPlaceholder('仅填角色可见的表达指导').fill('合成设定')
  await settings.getByRole('button', { name: '保存引擎设置', exact: true }).click()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(row.getByText('0 人试用', { exact: false })).toBeVisible()
  await settings.getByTestId('engine-pilot').click()
  await page.getByRole('option').filter({ hasText: /^[a-f0-9]{16,24}$/ }).click()
  await settings.getByRole('button', { name: '授权试用', exact: true }).click()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(row.getByText('1 人试用', { exact: false })).toBeVisible()
  await settings.getByRole('button', { name: 'Close this dialog' }).click()
  await row.getByRole('button', { name: '恢复 Legacy' }).click()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(row.getByRole('button', { name: '恢复 Legacy' })).toHaveCount(0)
  await page.getByRole('link', { name: '操作日志' }).click()
  await expect(page.getByRole('cell', {name: 'conversation_pilot', exact: true})).toBeVisible()
  expect((await request.get('/v2/admin/personas')).status()).toBe(401)
})

test('消息样式可设置且刷新后保留', async ({ page }) => {
  await page.goto('/admin/')
  await page.getByLabel('用户名').fill(adminUser)
  await page.getByLabel('密码').fill(adminPassword)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('link', { name: '人格管理' }).click()
  const row = page.getByRole('row').filter({ hasText: 'ace_taffy' })
  await row.getByRole('button', { name: '消息样式', exact: true }).click()
  const panel = page.getByRole('dialog', { name: /^TAFFY.*消息样式$/ })
  await panel.locator('.el-select').first().click()
  await page.getByRole('option', { name: '自然短句', exact: true }).click()
  await panel.getByRole('button', { name: '保存消息样式' }).click()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('消息样式已保存')).toBeVisible()
  await page.reload()
  await row.getByRole('button', { name: '消息样式', exact: true }).click()
  await expect(panel.getByText('自然短句', { exact: true })).toBeVisible()
})

test('双渠道独立心跳、用户筛选和受控恢复', async ({ page, request }) => {
  const report = (instance: string, accounts: number) => ({ instance: instance.repeat(32), version: 'c2006a3', accounts, bindings: accounts })
  const heartbeat = (channel: string, instance: string, accounts: number) => request.post('/v2/channel/heartbeat?online=true', {
    headers: { Authorization: 'Bearer ' + channel.repeat(48) }, data: report(instance, accounts),
  })
  expect((await heartbeat('q', 'a', 1)).status()).toBe(204)
  expect((await heartbeat('w', 'b', 3)).status()).toBe(204)
  await page.goto('/admin/')
  await page.getByLabel('用户名').fill(adminUser)
  await page.getByLabel('密码').fill(adminPassword)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('link', { name: '渠道管理' }).click()
  const wx = page.getByRole('row').filter({ hasText: '微信 iLink' })
  await expect(wx.getByText('3 / 3')).toBeVisible()
  await expect(wx.getByText('在线', { exact: true })).toBeVisible()
  await wx.getByRole('button', { name: '请求恢复' }).click()
  await page.getByRole('button', { name: '确认执行', exact: true }).click()
  await expect(page.getByText('操作已保存')).toBeVisible()
  expect((await heartbeat('q', 'a', 1)).headers()['x-bff-adapter-restart']).toBeUndefined()
  expect((await heartbeat('w', 'b', 3)).headers()['x-bff-adapter-restart']).toBe('1')
  await page.getByRole('link', { name: '用户管理' }).click()
  await page.getByTestId('user-channel-filter').click()
  await page.getByRole('option', { name: '微信 iLink', exact: true }).click()
  await expect(page.getByRole('cell', { name: '微信 iLink', exact: true })).toHaveCount(1)
  await expect(page.getByRole('cell', { name: 'QQ', exact: true })).toHaveCount(0)
})

test('质量列表脱敏、详情受控以及审计导出', async ({ page, request }) => {
  expect((await request.get('/v2/admin/quality/turns')).status()).toBe(401)
  await page.goto('/admin/')
  await page.getByLabel('用户名').fill(adminUser)
  await page.getByLabel('密码').fill(adminPassword)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await page.getByRole('link', { name: '质量管理' }).click()
  await expect(page.getByRole('heading', { name: '授权语料' })).toBeVisible()
  await expect(page.getByText('合成测试输入')).toHaveCount(0)
  await page.getByRole('button', { name: '详情', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '授权语料详情' })
  await expect(dialog.getByText('合成测试输入')).toBeVisible()
  await expect(dialog.getByText('合成确认回复')).toBeVisible()
  await dialog.getByRole('button', { name: 'Close this dialog' }).click()
  await page.getByRole('button', { name: '导出当前筛选' }).click()
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: '确认', exact: true }).click()
  expect((await download).suggestedFilename()).toBe('bigfatfish-quality.jsonl')
  await page.getByRole('link', { name: '操作日志' }).click()
  await expect(page.getByRole('cell', { name: 'quality_export', exact: true })).toBeVisible()
})

/*
 * This is the only case in this suite that talks to the real candidate API.
 * It boots its own start_candidate.py process on 127.0.0.1:18735 so the real
 * login, session cookie, CSRF gate, RuntimeControl switch, Pi handshake and
 * task queue are not mixed with the mocked cases above. No page.route mock is
 * used anywhere below, and no network/production service is contacted.
 */
test('真实后端：Runtime 切换、忙碌拒绝、握手失败保留配置与持久会话', async ({ browser }) => {
  test.setTimeout(180_000)
  const python = fileURLToPath(new URL('../../.venv/bin/python', import.meta.url))
  const webRoot = fileURLToPath(new URL('..', import.meta.url))
  const candidate = fileURLToPath(new URL('./start_candidate.py', import.meta.url))
  const server = spawn(python, [candidate], {
    cwd: webRoot,
    env: { ...process.env, BFF_E2E_PORT: '18735' },
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  let logs = ''
  const workerPids: number[] = []
  server.stdout?.on('data', chunk => { logs += String(chunk) })
  server.stderr?.on('data', chunk => { logs += String(chunk) })

  try {
    const deadline = Date.now() + 30_000
    let healthy = false
    while (Date.now() < deadline) {
      if (server.exitCode !== null) throw new Error('candidate server exited:\n' + logs)
      try {
        if ((await fetch(realOrigin + '/health')).ok) {
          healthy = true
          break
        }
      } catch {
        // The candidate is still starting.
      }
      await delay(100)
    }
    if (!healthy) throw new Error('candidate server did not become healthy:\n' + logs)

    const context = await browser.newContext({ baseURL: realOrigin })
    const page = await context.newPage()
    try {
      const anonymous = await browser.newContext()
      const anonymousPage = await anonymous.newPage()
      await anonymousPage.goto(realOrigin + '/admin/#/runtime')
      await expect(anonymousPage.getByLabel('用户名')).toBeVisible()
      await expect(anonymousPage.getByRole('button', { name: '登录', exact: true })).toBeVisible()
      await anonymous.close()

      expect(
        (await page.request.post('/__e2e__/pi-worker', { data: { mode: 'fail' } })).ok(),
      ).toBeTruthy()
      await page.goto('/admin/')
      await page.getByLabel('用户名').fill(adminUser)
      await page.getByLabel('密码').fill(adminPassword)
      await page.getByRole('button', { name: '登录', exact: true }).click()
      await expect(page.getByRole('heading', { name: '运行总览' })).toBeVisible()

      // The real HttpOnly session cookie survives a reload.
      await page.reload()
      await expect(page.getByRole('heading', { name: '运行总览' })).toBeVisible()
      const session = await page.request.get('/v2/admin/session')
      expect(session.ok()).toBeTruthy()
      const { csrf } = (await session.json()) as { csrf: string }
      expect(csrf.length).toBeGreaterThan(16)

      // A high-risk operation without the CSRF token is rejected by the real API.
      const forged = await page.request.post('/v2/admin/operations', {
        headers: { Origin: realOrigin },
        data: { action: 'runtime_switch', runtime: 'pi', confirmation: 'forged-nonce' },
      })
      expect(forged.status()).toBe(403)

      await page.goto('/admin/#/runtime')
      await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')

      const initial = (await (await page.request.get('/v2/admin/runtime')).json()) as {
        services: Record<string, { worker_available: boolean }>
      }
      test.skip(
        !Object.values(initial.services).length
          || Object.values(initial.services).some(service => service.worker_available !== true),
        'candidate Pi worker dependencies are unavailable',
      )

      // A failed handshake must be rejected and must not be persisted.
      await page.getByRole('button', { name: '切换到 Pi', exact: true }).click()
      await expect(page.getByRole('dialog')).toContainText('确认将全部渠道切换到 Pi Runtime')
      await page.getByRole('button', { name: '确认切换', exact: true }).click()
      await expect(page.locator('.el-alert').filter({ hasText: /Pi Runtime/ })).toBeVisible()
      await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')
      let runtime = (await (await page.request.get('/v2/admin/runtime')).json()) as {
        configured_runtime: string
        effective_runtime: string
        services: Record<string, { pi: { health: string; pid: number; sdk_version: string } }>
      }
      expect(runtime.configured_runtime).toBe('legacy')
      expect(runtime.effective_runtime).toBe('legacy')

      // The real pinned Pi worker now completes the handshake for both channels.
      expect(
        (await page.request.post('/__e2e__/pi-worker', { data: { mode: 'ok' } })).ok(),
      ).toBeTruthy()
      await page.getByRole('button', { name: '切换到 Pi', exact: true }).click()
      await page.getByRole('button', { name: '确认切换', exact: true }).click()
      await expect(page.getByText('已切换到 Pi Runtime', { exact: true })).toBeVisible()
      await expect(page.getByTestId('configured-runtime')).toHaveText('Pi Agent Core')
      await expect(page.getByTestId('effective-runtime')).toHaveText('Pi Agent Core')
      for (const channel of ['qq', 'ilink']) {
        const card = page.getByTestId(`runtime-service-${channel}`)
        await expect(card.getByText('1.8.0', { exact: true })).toBeVisible()
        await expect(card.getByText('正常', { exact: true })).toBeVisible()
      }
      runtime = (await (await page.request.get('/v2/admin/runtime')).json()) as typeof runtime
      expect(runtime.configured_runtime).toBe('pi')
      expect(runtime.effective_runtime).toBe('pi')
      const channelPids: number[] = []
      for (const channel of ['qq', 'ilink']) {
        const status = runtime.services[channel].pi
        expect(status.health).toBe('ready')
        expect(status.pid).toBeGreaterThan(0)
        expect(status.sdk_version).toBe('1.8.0')
        channelPids.push(status.pid)
      }
      expect(new Set(channelPids).size).toBe(2)
      workerPids.push(...channelPids)

      // The persisted selection and the browser session both survive reload.
      await page.reload()
      await expect(page.getByTestId('configured-runtime')).toHaveText('Pi Agent Core')
      await expect(page.getByTestId('effective-runtime')).toHaveText('Pi Agent Core')
      await expect(page.getByRole('button', { name: '登录', exact: true })).toHaveCount(0)

      // Leave one real task waiting for its adapter receipt; a switch is busy.
      const submitted = await page.request.post('/v2/messages', {
        headers: channelAuth,
        data: {
          account: e2eAccount,
          sender: e2eSender,
          message_id: 'e2e-busy-' + Date.now().toString(36),
          text: '你好',
        },
      })
      expect(submitted.status()).toBe(202)
      const job = (await submitted.json()) as TaskView
      await waitForReply(page.request, job.id)

      await page.getByRole('button', { name: '回退 Legacy', exact: true }).click()
      await page.getByRole('button', { name: '确认回退', exact: true }).click()
      await expect(page.locator('.el-alert').filter({ hasText: '渠道仍有任务' })).toBeVisible()
      await expect(page.getByTestId('effective-runtime')).toHaveText('Pi Agent Core')
      runtime = (await (await page.request.get('/v2/admin/runtime')).json()) as typeof runtime
      expect(runtime.configured_runtime).toBe('pi')
      expect(runtime.effective_runtime).toBe('pi')

      // Acknowledge the reply like a real adapter, then the switch can proceed.
      await claimAndReceipt(page.request, job.id)
      await waitForCompletion(page.request, job.id)
      await page.waitForTimeout(300)
      await page.getByRole('button', { name: '回退 Legacy', exact: true }).click()
      await page.getByRole('button', { name: '确认回退', exact: true }).click()
      await expect(page.getByText('已回退到 Legacy Runtime', { exact: true })).toBeVisible()
      await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')
      runtime = (await (await page.request.get('/v2/admin/runtime')).json()) as typeof runtime
      expect(runtime.configured_runtime).toBe('legacy')
      expect(runtime.effective_runtime).toBe('legacy')
    } finally {
      await context.close()
    }
  } finally {
    if (server.exitCode === null) {
      await new Promise<void>(resolve => {
        const timer = setTimeout(() => {
          server.kill('SIGKILL')
          resolve()
        }, 15_000)
        server.once('exit', () => {
          clearTimeout(timer)
          resolve()
        })
        server.kill('SIGTERM')
      })
    }
    // Core close must stop both channel-owned Pi workers; a surviving PID is a leak.
    for (const pid of workerPids) {
      await expect.poll(() => {
        try {
          process.kill(pid, 0)
          return true
        } catch {
          return false
        }
      }).toBe(false)
    }
  }
})

test('每日文学创作配置持久化、部署批准限制与窄屏', async ({ page }) => {
  await page.goto('/admin/')
  await page.locator('#admin-username').fill(adminUser)
  await page.locator('#admin-password').fill(adminPassword)
  await page.getByRole('button', { name: '登录' }).click()
  await page.getByRole('link', { name: /每日文学创作/ }).click()
  await expect(page.getByRole('heading', { name: '每日文学创作', exact: true })).toBeVisible()
  await expect(page.getByText('暂无订阅')).toBeVisible()
  await expect(page.getByText(/iLink 等待近期会话/)).toBeVisible()
  await expect(page.getByRole('switch').first()).toBeDisabled()
  const zone = page.getByTestId('daily-writing-zone')
  await zone.fill('Asia/Tokyo')
  await page.getByRole('button', { name: '保存配置' }).click()
  await expect(page.getByText('配置已保存')).toBeVisible()
  await page.reload()
  await expect(page.getByTestId('daily-writing-zone')).toHaveValue('Asia/Tokyo')
  await page.setViewportSize({ width: 390, height: 850 })
  await expect(page.getByRole('button', { name: '保存配置' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '订阅与最近任务' })).toBeVisible()
  await page.getByTestId('daily-writing-zone').fill('Asia/Shanghai')
  await page.getByRole('button', { name: '保存配置' }).click()
  await expect(page.getByText('配置已保存')).toBeVisible()
})

test('W4 日期选择、后台审阅授权与纯文本预览', async ({ page, request }) => {
  const prepared = await request.post('/__e2e__/daily-writing')
  expect(prepared.ok()).toBeTruthy()
  const fixture = await prepared.json() as { day: string }
  await page.goto('/admin/')
  await page.locator('#admin-username').fill(adminUser)
  await page.locator('#admin-password').fill(adminPassword)
  await page.getByRole('button', { name: '登录' }).click()
  await page.getByRole('link', { name: /每日文学创作/ }).click()
  await page.getByRole('button', { name: '选择日期' }).first().click()
  await expect(page.getByRole('combobox', { name: '本次生成模型' })).toBeVisible()
  await expect(page.getByText(/写作 Skill v1.1.0/)).toBeVisible()
  const target = page.getByTestId('writing-target-date')
  await target.fill(fixture.day)
  await target.blur()
  await expect(page.getByRole('button', { name: '预览作品' })).toBeEnabled()
  await page.getByRole('button', { name: '预览作品' }).click()
  await expect(page.getByText('<img src=x onerror=alert(1)>', { exact: true })).toBeVisible()
  await expect(page.locator('.private-article img')).toHaveCount(0)
  await page.getByRole('button', { name: '激活每日' }).click()
  await page.locator('.el-message-box__btns .el-button--primary').click()
  await expect(page.getByRole('button', { name: '关闭每日' })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 850 })
  await expect(page.getByRole('heading', { name: '指定日期创作' })).toBeVisible()
})
