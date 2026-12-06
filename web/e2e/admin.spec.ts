import { test, expect } from '@playwright/test'

const adminUser = 'uiadmin'
const adminPassword = 'PlaywrightAdminPassword2026'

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
  await page.getByRole('button', { name: 'OK', exact: true }).click()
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
