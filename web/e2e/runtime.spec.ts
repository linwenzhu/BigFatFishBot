import { test, expect } from '@playwright/test'

/*
 * Frontend contract tests: every case below intercepts /v2/admin/runtime with
 * page.route. They do not talk to the real backend. The real RuntimeControl
 * switch/handshake case lives in admin.spec.ts and boots start_candidate.py.
 */

const session = { csrf: 'runtime-panel-synthetic-session' }
const overview = { ready: true, tasks: [], channels: {} }

function runtimeFixture(activeRuns: number) {
  return {
    configured_runtime: 'pi',
    effective_runtime: 'legacy',
    fallback: true,
    services: {
      qq: {
        configured_runtime: 'pi',
        effective_runtime: 'legacy',
        fallback: true,
        fallback_reason: 'worker_unavailable',
        pi: {
          available: true,
          sdk_version: '1.8.0',
          worker: { running: true, health: 'healthy', pid: 4242, restarts: 2, last_error: 'worker_exit' },
          active_runs: activeRuns,
          max_concurrent_runs: 2,
          stats: {
            model_calls: 4, tool_calls: 3, input_tokens: 120, output_tokens: 45,
            trusted_cost_micros: 1234, total_elapsed_ms: 5678,
          },
          recent: [
            {
              run_id: 'turn-abc123', status: 'ok', stop_reason: 'end_turn',
              configured_runtime: 'pi', executed_runtime: 'pi',
              model_calls: 2, tool_calls: 1, input_tokens: 60, output_tokens: 20,
              trusted_cost_micros: 700, elapsed_ms: 2000,
              events: [
                { type: 'agent_start' },
                { type: 'tool_execution_start', toolName: 'memory_search', toolCallId: 'call-1', duration_ms: 120 },
                { type: 'tool_execution_end', toolName: 'memory_search', toolCallId: 'call-1', duration_ms: 120, isError: false },
                { type: 'agent_end', duration_ms: 2000 },
              ],
              // These fields must never be rendered by the panel.
              raw_message: '绝密消息内容', reasoning: '隐藏推理',
              arguments: { secret: 'tool-private-argument' }, api_key: 'sk-secret-key',
            },
            {
              run_id: 'turn-def456', status: 'timeout', stop_reason: 'timeout',
              error_category: 'timeout', model_calls: 1, tool_calls: 0, elapsed_ms: 9000,
              configured_runtime: 'pi', executed_runtime: 'legacy', fallback: true,
              fallback_reason: 'timeout',
              events: [{
                type: 'error', error_category: 'timeout',
                raw_error: 'Error: leaked secret text', message: '绝密消息内容',
              }],
            },
          ],
        },
      },
      ilink: { pi: { available: true, recent: [] } },
    },
  }
}

test('Runtime 面板显示配置/生效与指标，事件轨迹只含脱敏元数据并支持手动刷新', async ({ page }) => {
  let calls = 0
  let activeRuns = 1
  await page.route('**/v2/admin/session', route => route.fulfill({ json: session }))
  await page.route('**/v2/admin/overview', route => route.fulfill({ json: overview }))
  await page.route('**/v2/admin/runtime', async route => {
    calls += 1
    await route.fulfill({ json: runtimeFixture(activeRuns) })
  })

  await page.goto('/admin/#/runtime')
  await expect(page.getByRole('heading', { name: 'Agent Runtime' })).toBeVisible()
  await expect(page.getByTestId('configured-runtime')).toHaveText('Pi Agent Core')
  await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')
  await expect(page.getByTestId('global-fallback')).toBeVisible()

  const qq = page.getByTestId('runtime-service-qq')
  await expect(qq.getByTestId('runtime-fallback-qq')).toBeVisible()
  await expect(qq.getByText('原因：Worker 不可用', { exact: true })).toBeVisible()
  await expect(qq.getByText('1.8.0', { exact: true })).toBeVisible()
  await expect(qq.getByText('正常', { exact: true })).toBeVisible()
  await expect(qq.getByText('1 / 2', { exact: true })).toBeVisible()
  await expect(qq.getByText('Pi', { exact: true })).toBeVisible()
  await expect(qq.getByText('4 / 3', { exact: true })).toBeVisible()
  await expect(qq.getByText('120 / 45', { exact: true })).toBeVisible()
  await expect(qq.getByText('$0.0012', { exact: true })).toBeVisible()
  await expect(qq.getByText('5.7 s', { exact: true })).toBeVisible()

  await qq.locator('details.runtime-run').first().locator('summary').click()
  const trace = qq.getByTestId('event-trace').first()
  await expect(trace).toBeVisible()
  await expect(trace.getByText('工具开始', { exact: true })).toBeVisible()
  await expect(trace.getByText('工具 memory_search', { exact: true }).first()).toBeVisible()
  await expect(trace.getByText('调用 ID call-1', { exact: true }).first()).toBeVisible()
  await expect(trace.getByText('耗时 120 ms', { exact: true }).first()).toBeVisible()

  for (const secret of [
    '绝密消息内容', '隐藏推理', 'tool-private-argument', 'sk-secret-key', 'Error: leaked secret text',
  ]) {
    await expect(page.getByText(secret, { exact: false })).toHaveCount(0)
  }

  const summaries = qq.locator('details.runtime-run summary')
  await expect(summaries.first()).toContainText('Pi')
  await expect(summaries.nth(1)).toContainText('回退')
  await expect(summaries.nth(1)).toContainText('Legacy')

  const before = calls
  activeRuns = 0
  await page.getByTestId('runtime-refresh').click()
  await expect.poll(() => calls).toBeGreaterThan(before)
  await expect(qq.getByText('0 / 2', { exact: true })).toBeVisible()
  await expect(page.locator('.runtime-refreshed')).toContainText('最后刷新')
})

test('切换 Runtime 需要确认，取消不发请求，失败时保留原生效状态', async ({ page }) => {
  let confirmations = 0
  const confirmBodies: unknown[] = []
  await page.route('**/v2/admin/session', route => route.fulfill({ json: session }))
  await page.route('**/v2/admin/overview', route => route.fulfill({ json: overview }))
  await page.route('**/v2/admin/runtime', route => route.fulfill({
    json: {
      configured_runtime: 'legacy', effective_runtime: 'legacy',
      services: { qq: { pi: { available: true, sdk_version: '1.8.0', worker: { running: true, health: 'healthy' } } } },
    },
  }))
  await page.route('**/v2/admin/confirmation', async route => {
    confirmations += 1
    confirmBodies.push(route.request().postDataJSON())
    await route.fulfill({ json: { confirmation: 'runtime-nonce' } })
  })
  await page.route('**/v2/admin/operations', route => route.fulfill({
    status: 409, json: { detail: '请等待当前任务结束' },
  }))

  await page.goto('/admin/#/runtime')
  await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')

  await page.getByRole('button', { name: '切换到 Pi', exact: true }).click()
  await expect(page.getByRole('dialog')).toBeVisible()
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(confirmations).toBe(0)

  await page.getByRole('button', { name: '切换到 Pi', exact: true }).click()
  await page.getByRole('button', { name: '确认切换', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(confirmations).toBe(1)
  expect(confirmBodies[0]).toEqual({ action: 'runtime_switch', runtime: 'pi' })
  await expect(page.locator('.el-alert').filter({ hasText: '请等待当前任务结束' })).toBeVisible()
  await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')
  await expect(page.getByRole('button', { name: '切换到 Pi', exact: true })).toBeEnabled()
})

test('回退 Legacy 成功；Runtime 接口返回 401 时回到登录页', async ({ page }) => {
  let effective = 'pi'
  let runtimeStatus = 200
  await page.route('**/v2/admin/session', route => route.fulfill({ json: session }))
  await page.route('**/v2/admin/overview', route => route.fulfill({ json: overview }))
  await page.route('**/v2/admin/runtime', async route => {
    if (runtimeStatus !== 200) {
      await route.fulfill({ status: runtimeStatus, json: { detail: '登录已过期' } })
      return
    }
    await route.fulfill({
      json: {
        configured_runtime: 'pi', effective_runtime: effective,
        services: { qq: { pi: { available: true, worker: { running: true, health: 'healthy' } } } },
      },
    })
  })
  await page.route('**/v2/admin/confirmation', async route => {
    await route.fulfill({ json: { confirmation: 'runtime-nonce' } })
  })
  await page.route('**/v2/admin/operations', async route => {
    const body = route.request().postDataJSON()
    effective = body.runtime
    await route.fulfill({ json: { ok: true, active: effective } })
  })

  await page.goto('/admin/#/runtime')
  await expect(page.getByTestId('effective-runtime')).toHaveText('Pi Agent Core')

  await page.getByRole('button', { name: '回退 Legacy', exact: true }).click()
  await expect(page.getByRole('dialog')).toContainText('回退到 Legacy Runtime')
  await page.getByRole('button', { name: '确认回退', exact: true }).click()
  await expect(page.getByText('已回退到 Legacy Runtime', { exact: true })).toBeVisible()
  await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')

  runtimeStatus = 401
  await page.getByTestId('runtime-refresh').click()
  await expect(page.getByRole('button', { name: '登录', exact: true })).toBeVisible()
  await expect(page.getByLabel('用户名')).toBeVisible()
})

test('兼容旧版 active / recent 结构，缺失新字段时显示“未提供”且不报错', async ({ page }) => {
  await page.route('**/v2/admin/session', route => route.fulfill({ json: session }))
  await page.route('**/v2/admin/overview', route => route.fulfill({ json: overview }))
  await page.route('**/v2/admin/runtime', route => route.fulfill({
    json: {
      active: 'legacy',
      legacy: true,
      services: {
        qq: {
          active: 'legacy',
          pi: {
            available: true, active: false, running: false, pid: null, restarts: 0, last_error: null,
            recent: [{ status: 'ok', stop_reason: 'end_turn', model_calls: 2, tool_calls: 1, elapsed_ms: 1500, error: null }],
          },
        },
        ilink: { active: 'legacy', pi: { available: false, recent: [] } },
      },
    },
  }))

  await page.goto('/admin/#/runtime')
  await expect(page.getByTestId('configured-runtime')).toHaveText('未提供')
  await expect(page.getByTestId('effective-runtime')).toHaveText('Legacy Runtime')
  await expect(page.locator('.el-alert')).toHaveCount(0)
  const qq = page.getByTestId('runtime-service-qq')
  await expect(qq.getByText('未运行', { exact: true })).toBeVisible()
  await expect(qq.getByText('2 / 1', { exact: true }).first()).toBeVisible()
  await expect(qq.getByText('1.5 s', { exact: true }).first()).toBeVisible()
})
