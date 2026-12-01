import { test, expect } from '@playwright/test'

const credential = 'bffPlaywrightSyntheticAdminCredential20261201'

test('管理台真实登录、审批、脱敏审计与退出', async ({ page, request }, info) => {
  expect((await request.get('/v2/admin/overview')).status()).toBe(401)
  expect((await request.get('/v2/admin/overview', {
    headers: { Authorization: 'Bearer ' + 'q'.repeat(48) },
  })).status()).toBe(401)
  await page.goto('/admin/')
  await page.getByLabel('管理凭证').fill('wrong')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByText('登录失败', { exact: true })).toBeVisible()
  await page.getByLabel('管理凭证').fill(credential)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '运行总览' })).toBeVisible()
  await expect(page.getByText('暂无消息任务')).toBeVisible()
  await page.screenshot({ path: process.env.BFF_SCREENSHOT || info.outputPath('overview.png') })
  await page.getByRole('link', { name: '用户管理' }).click()
  await page.getByRole('button', { name: '批准', exact: true }).click()
  await page.getByRole('button', { name: '确认执行', exact: true }).click()
  await expect(page.getByText('操作已保存')).toBeVisible()
  await expect(page.getByRole('cell', { name: '已批准', exact: true })).toBeVisible()
  await expect(page.getByRole('cell', { name: '待同意', exact: true })).toBeVisible()
  await page.getByRole('link', { name: '操作日志' }).click()
  await expect(page.getByRole('cell', { name: 'allow', exact: true })).toBeVisible()
  await page.getByRole('link', { name: '人格管理' }).click()
  await page.getByRole('button', { name: '版本', exact: true }).click()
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
