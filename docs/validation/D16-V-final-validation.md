# D16-V 最终验收

基线：`83c901db666ed9fb9f667ae5badb65a9159484f4`；分支 `dsh/d16-pi-runtime`。本轮无真实付费调用、无生产部署、无人物设定修改。

## 完成矩阵

| 项 | 状态 | 证据 |
|---|---|---|
| S210 管理台强制握手 | 完成 | `RuntimeControl` 调用 `validate(force=True)`；双渠道都验证成功才写共享配置；新增 `test_admin_switch_always_forces_a_fresh_worker_handshake`；RuntimeControl 20 passed |
| S211 健康查询竞态 | 完成 | Bridge 新增 `health_existing(pid,generation)`，发送锁内二次校验、响应后再次校验、绝不 `_ensure_ready`；`_refresh_health_if_alive` 使用它；Bridge 31 passed |
| S212 授权撤回 | 部分完成 | Agent 运行新增独立 watcher，撤回时取消 Agent Task、禁止最终回复；`test_consent_withdrawal_cancels_agent_before_final_reply` 通过；工具执行中/两轮规划间的独立测试未新增，最终生成撤回由既有 D11 测试覆盖 |
| S213 默认预算 HTTP | 部分完成 | 新增默认 4/1/80k/50k/2 的 HTTP 顺序双工具测试（4 次模型、两次工具、证据、账本）与规划耗尽测试；Token/费用上限由 `test_turn_execution_budget` 覆盖，未走 HTTP |
| S214 双渠道隔离 | 部分完成 | 新增双 Bot/双 Store/双 Worker 测试：PID 不同、模型提示词和聊天历史不交叉；渠道取消与单 Worker 崩溃的独立测试未新增 |
| S215 SillyTavern 证据 | **未完成** | 未新增 Pi 真实 Worker + ST Native/fallback 的独立集成测试；既有 ST 测试不覆盖 Pi 证据注入 |
| S216 管理台回归 | 部分完成 | `admin.spec.ts` 已改为用户名/密码登录；Playwright admin 6 + runtime 4 = 10 passed；真实后端 Runtime 切换、忙碌拒绝、握手失败保存原配置仍以 mock 覆盖，未做真实后端浏览器验收 |
| S217 生产环境只读检查 | 完成 | 见下文；未修改/重启生产 |
| S218 真实模型准备 | 完成（仅准备） | `scripts/d16_pi_provider_acceptance.py` 默认 dry-run；`--approve-paid` 也拒绝执行，等待独立批准 |
| S219 发布回滚方案 | 完成（文档） | [D16 发布与回滚](../deployment/D16-release-and-rollback.md)；未部署 |
| S220 全量回归 | 完成 | Python 510 passed / 2 skipped；Worker 20；Bridge 31；RuntimeControl 20；ProviderTranscript 20；Budget 14；Playwright 10；Ruff/typecheck/Vite 通过 |

## S217 生产只读检查

- 生产根目录：`~/Library/Application Support/BigFatFishBot-D14/3614b03`，存在。
- Core 进程：`app/.venv/bin/python -m bigfatfish.unified.cli core --env-file .../state/core.env --dual-config .../state/dual.json --admin-dist .../app/web/dist`。
- launchd：`com.bigfatfishbot.v2.candidate.core`、`.qq`、`.ilink` 运行中；core 的 launchd 日志在 `state/core.log`。
- 生产 release 标识：适配器参数 `b49b0ad5efe34ea170f7bf090fe034df89e6beef`；`app` 目录不是 git checkout，不能从目录读取 commit。
- Node：交互式 `/opt/homebrew/bin/node` v26.12.1，满足 >=22.19。
- **launchd 默认 PATH 为 `/usr/bin:/bin:/usr/sbin:/sbin`，不包含 `/opt/homebrew/bin`**；若启用 Pi，必须显式使用绝对 Node 路径或修正 launchd PATH。
- 生产 app 当前没有 `runtimes/pi` 构建产物/Pi SDK；候选工作树有 `runtimes/pi/dist` 和 `node_modules/@earendil-works/{pi-agent-core,pi-ai,...}`。
- 生产没有 `state/agent-runtime.json`，当前实际 Runtime 为 Legacy。
- 数据库/角色/状态：`state/qq`、`state/ilink`、`roles`、`reply-delivery.json`、`state/*.env`、`state/dual.json`；模型选择/Provider 配置文件存在；未打印 API Key、令牌、聊天正文或密钥值。
- 候选工作树 HEAD：`83c901d`（检查时）；生产未部署候选。

## 未完成 / 限制

- S212 工具执行中撤回、两轮规划间撤回的独立测试未完成；已实现的 watcher 覆盖 Agent 整体与最终生成，但未逐阶段测试。
- S214 渠道取消、单 Worker 崩溃不影响另一渠道的独立测试未完成。
- S215 完全未完成。
- S216 真实后端浏览器 Runtime 切换/忙碌/握手失败未完成；Playwright 的 Runtime 用例使用 mock API。
- 真实 Provider、真实网页、手机送达、真实付费 A/B 未执行；不得宣称通过。
- 生产未部署，Pi 未启用，默认 Legacy。

## 命令与结果

```text
env -i HOME="$HOME" PATH="$PATH" PYTHONPATH="$PWD/src" <venv>/bin/python -m pytest -q
510 passed, 2 skipped

npm --prefix runtimes/pi test       20 passed
npm --prefix runtimes/pi run typecheck  passed
uv run ruff check .                 passed
uv run ruff format --check .        passed
npm --prefix web run typecheck      passed
npm --prefix web run build          passed
BFF_TEST_CHROMIUM=<chrome> npx playwright test e2e/admin.spec.ts e2e/runtime.spec.ts
10 passed
```
