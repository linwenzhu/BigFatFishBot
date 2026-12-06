# D16-V 最终验收

基线：`83c901db666ed9fb9f667ae5badb65a9159484f4`；分支 `dsh/d16-pi-runtime`。本轮无真实付费调用、无生产部署、无人物设定修改。

## 完成矩阵

| 项 | 状态 | 证据 |
|---|---|---|
| S210 管理台强制握手 | 完成 | `RuntimeControl` 调用 `validate(force=True)`；双渠道都验证成功才写共享配置；新增 `test_admin_switch_always_forces_a_fresh_worker_handshake`；RuntimeControl 20 passed |
| S211 健康查询竞态 | 完成 | Bridge 新增 `health_existing(pid,generation)`，发送锁内二次校验、响应后再次校验、绝不 `_ensure_ready`；`_refresh_health_if_alive` 使用它；Bridge 32 passed |
| S212 授权撤回 | 完成 | Agent 运行 watcher 覆盖模型、工具、两轮规划间撤回；最终生成撤回由 D11 覆盖；用户 B 正常运行；工具阻塞撤回测试通过 |
| S213 默认预算 HTTP | 完成 | 默认 4/1/80k/50k/2 的 HTTP 顺序双工具、规划耗尽测试通过；Token/费用上限由 `test_turn_execution_budget` 单元测试覆盖（调用前预留、失败不返还） |
| S214 双渠道隔离 | 完成 | 双 Worker PID/生命周期、相同用户字符串下的历史/记忆/模型提示隔离、渠道取消隔离、单 Worker 崩溃不重启另一渠道、关闭无残留均通过 |
| S215 SillyTavern 证据 | 完成 | 新增 2 项真实 Pi Worker + SillyTavern Native/既有 Legacy fallback 测试：证据恰一次、角色/世界书/时间保留、无协议泄漏、预算/工具计数正确 |
| S216 管理台回归 | 完成 | 旧登录选择器修复；Playwright 11 passed；新增独立真实后端 `:18735` 用例：真实登录/会话/CSRF、握手失败保持 Legacy、双 Worker PID、忙碌 409、回退、无残留；mock 用例单独标注 |
| S217 生产环境只读检查 | 完成 | 见下文；未修改/重启生产 |
| S218 真实模型准备 | 完成（仅准备） | `scripts/d16_pi_provider_acceptance.py` 默认 dry-run；`--approve-paid` 也拒绝执行，等待独立批准 |
| S219 发布回滚方案 | 完成（文档） | [D16 发布与回滚](../deployment/D16-release-and-rollback.md)；未部署 |
| S220 全量回归 | 完成 | Python 532 passed / 4 skipped；Worker 20；Bridge 32；RuntimeControl 20；ProviderTranscript 20；Budget 14；S215 2；Playwright 11；Ruff/typecheck/Vite 通过 |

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

- S212 已完成；S215/S216/S214 已完成。


- S213 Token/费用场景以预算单元测试覆盖，未单独走完整 HTTP；真实 Provider/手机/付费验收未执行。
- 真实 Provider、真实网页、手机送达、真实付费 A/B 未执行；不得宣称通过。
- 生产未部署，Pi 未启用，默认 Legacy。

## 命令与结果

```text
env -i HOME="$HOME" PATH="$PATH" PYTHONPATH="$PWD/src" <venv>/bin/python -m pytest -q
532 passed, 4 skipped

npm --prefix runtimes/pi test       20 passed
npm --prefix runtimes/pi run typecheck  passed
uv run ruff check .                 passed
uv run ruff format --check .        passed
npm --prefix web run typecheck      passed
npm --prefix web run build          passed
BFF_TEST_CHROMIUM=<chrome> npx playwright test e2e/admin.spec.ts e2e/runtime.spec.ts
11 passed
```
