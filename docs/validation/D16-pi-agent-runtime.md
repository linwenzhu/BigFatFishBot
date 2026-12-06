# D16 — Pi Agent Runtime 验收

## 范围与结论

本轮交付可运行的 **Pi Agent Runtime 候选**：真实 Pi Agent Core 1.8.0 + 常驻 Node Worker + Python 双向 JSON-RPC Bridge + Model/Tool Gateway + Runtime 切换/回退 + 管理台页面。

- 当前默认仍是 **Legacy**；未启用 Pi，未部署生产。
- 普通闲聊不进入 Pi；只有现有 `Route.plan` 为真的复杂工具任务会进入 Pi 规划。
- 最终人格回复仍由 SillyTavern Native/fallback/Legacy 完成。
- 未做真实付费模型、真实网页、手机送达、浏览器管理台和生产验收。

## 上游与依赖

| 项目 | 值 |
|---|---|
| Pi 包 | `@earendil-works/pi-agent-core` 1.8.0 |
| Pi AI | `@earendil-works/pi-ai` 1.8.0 |
| 源码提交 | `0cee95fcf33fa33e59f953e04e23d61ae31ce455` |
| 许可证 | MIT |
| Node | `>=22.19.0`（本机 26.12.1） |
| 锁文件 | `runtimes/pi/package-lock.json` |

## 实现

- `runtimes/pi/src/main.ts` + `worker.ts` + `rpc.ts` + `messages.ts` + `model-stream.ts` + `tools.ts`：真实 `Agent`/Agent Loop；模型和工具通过 RPC 回调 Python。
- `src/bigfatfish/agent/bridge.py`：单常驻子进程、双向 JSON-RPC、并发请求、超时、取消、崩溃失败/懒重启、环境隔离。
- `src/bigfatfish/agent/pi_runtime.py`：Pi run 包装、消息/Completion 转换、次数/超时/状态记录。
- `src/bigfatfish/agent/runtime.py`：`pi_plan`，只在 `Route.plan` 且 Runtime=Pi 时替换原 `plan`；普通闲聊和确定性工具不变。
- `src/bigfatfish/unified/admin.py` + `web/src/RuntimePanel.vue`：Runtime 状态、切换/回退，复用登录、CSRF、确认和审计；默认 Legacy。
- `src/bigfatfish/settings.py`：`AGENT_RUNTIME`、`PI_RUNTIME_ENABLED`、`PI_WORKER_SCRIPT`、`PI_WORKER_COMMAND`、`PI_MAX_CONCURRENT_RUNS`。

## 验证结果

| 项 | 结果 |
|---|---|
| Python 全量 | **532 passed, 4 skipped** |
| Pi Bridge 专项 | **31 passed** |
| Pi Worker 专项 | **20 passed** |
| Worker TypeScript | `tsc --noEmit` 通过 |
| Web | Vite build 通过（RuntimePanel 2.98 kB） |
| End-to-end smoke | 真实 Node Pi Worker + Python fake model/tool：2 model calls + 1 tool call，事件/结果正确 |
| Ruff | lint/format 通过 |

Pi Worker 覆盖：单次文本、一次工具、连续两次工具、工具结果回传、工具错误/未知工具、模型错误、length、初始 toolResult、并发 run、超时、取消、模型/工具次数上限、无 API Key 启动/健康、非法方法/参数、重复 run_id/shutdown。

Bridge 覆盖：并发 model/tool 请求、事件、超时/迟到响应、Worker 崩溃/重启、取消、非法/超大/非对象消息、环境变量隔离、stderr、启动失败。

## R1–R7 修复验收

### R1 运行生命周期

- Bridge `_RunContext` 增加 active/cancelling/closed、callback_tasks、monotonic deadline；Worker 请求先验 run/状态/deadline，回调登记并在 finally 移除。
- 统一 `_terminate_run`：取消回调、通知 Worker、等待退出、关闭并从 run 表删除；用户取消、Python/Worker 超时、Worker 崩溃、Bridge/Core close 均走同一路径。
- 新增 6 项 lifecycle 测试（blocked handler 取消、迟到回调拒绝、并发 run 隔离、超时、Worker 崩溃、close），Bridge 共 31 passed。
- 不返还 ModelBudget 预留、不重发模型请求。

### R2 状态与防重复

- Python/TS 统一 `completed|failed|timeout|cancelled`；Python `PiRunStatus` 和 `PiRunResult` 记录 model/tool attempts、tokens、stop reason。
- 模型/工具 attempt 在调用前更新；Legacy fallback 仅在未 attempt、无证据、授权有效、仍有剩余时间/工具额度且 Worker 不可用/启动失败时发生。
- 已发生模型/工具调用后不重跑 Legacy；不重复获得完整额度。新增 fallback 与 attempt 测试。
- 原有成功次数和 Token 统计保留。

### R3 供应商工具消息

- 新增 `ProviderTranscriptState`：每轮冻结 ModelSnapshot/profile/adapter/capabilities/rates；只从可信 Completion 记录 tool_reasoning；按已验证 tool_call_id 恢复；Kimi 的 `reasoning_content` 仅在下一轮 assistant tool call 中恢复。
- 不在 SQLite、质量语料、日志、管理台或 Pi 状态中保存 reasoning；任务结束/失败/超时/取消关闭清理。
- 校验 tool call id/name/arguments/重复 ID/model identity/capability；不静默替换。
- 20 项 MockTransport/fake 测试覆盖 DeepSeek、Kimi、Mistral、AIHubMix-compatible、非法 ID/参数/能力/模型身份/清理。

### R4 Runtime 切换

- 新增 `RuntimeControl`：两渠道统一文件、稳定排序获取 gate、检查 accepting/jobs/inflight/workers、Pi 全渠道 `validate()`/health/协议/SDK/能力、先原子写文件后更新内存、失败保持旧状态。
- admin 已改为调用 RuntimeControl；GET `/runtime` 返回 configured/effective/fallback 与每渠道状态；保留 CSRF/确认/审计。
- 19 项控制测试 + admin 切换/拒绝测试；Core 重启读取统一文件；Legacy 回退。

### R5 Worker 健康与资源

- `PiRuntime.status()` 暴露 SDK/协议/PID/initialized/health/active runs/max concurrency/restarts/last error；`validate()` 完成 initialize+health。
- `PI_MAX_CONCURRENT_RUNS` 通过受限 `PI_WORKER_MAX_ACTIVE_RUNS` 传给每个 Worker；QQ/微信各一个 Worker；Core 模型信号量和预算仍限制总资源。
- Core close 调用 AgentRuntime.close，关闭两个 Worker；测试验证 close 后无 PID。

### R6 管理台

- RuntimePanel 展示 configured/effective、fallback、SDK/Worker 健康、活跃/上限、模型/工具次数、输入/输出 Token、可信可用费用、耗时、stop reason、逐运行事件轨迹；手动刷新；401 重新登录。
- 事件轨迹仅安全元数据；Playwright `runtime.spec.ts` **4 passed**（切换确认/取消、失败 409、回退、401、脱敏字段、刷新）。
- 真实后端字段为 `services.<channel>.pi/worker/recent`；UI 做兼容归一化。浏览器测试使用 mock API，未做真实登录后点击。

### R7 真实集成链路

- 新增 `tests/test_pi_integration.py`：真实 Node Pi Worker + `CoreService→Bot→AgentRuntime→ModelBudget→Fake Model→Executor→EvidenceContext→Legacy ConversationEngine`；普通闲聊和确定性时间工具不启动 Worker，复杂 calculation_plan 启动 Pi 并完成最终回复。
- 现有全量继续覆盖双渠道、授权、预算、SillyTavern Native/fallback、三人格、无重复发送。
- 未逐一执行任务书 13 项真实 Provider/网页/手机场景；真实付费对照需另行批准。

## 30 项验收映射

已覆盖（离线）：普通闲聊不增加 Pi 调用（现有全量）、单/多工具、时间、当前用户记忆、跨用户/权限（现有记忆与工具测试）、非法工具名/参数、模型/工具次数上限、模型/工具超时、Worker 崩溃/重启、用户取消、双渠道并发隔离（现有全量）、SillyTavern Native/fallback（现有全量）、三人格回归（现有全量）、模型切换（现有 D15 测试）、Runtime 切换/回退（管理 API 测试）、Core 重启/不重复发送（现有全量）、无密钥启动。

未覆盖：真实网页来源核验、真实 Provider tool call、管理员浏览器点击 RuntimePanel、真实手机送达、真实付费费用对照。

## S198 对照评估

已做一个**离线合成对照**：同一 Fake Model、同一 calculator 工具、同一 `2+2` 任务；Legacy `plan` 与 Pi `pi_plan` 都得到 1 次工具结果，模型调用均为 2 次。该对照只证明两条路径的契约一致，不证明任务完成率、费用或人格回复质量更优。

真实 Legacy/Pi 对照仍需真实模型付费授权；本轮未执行，不能据此认定 Pi 优于 Legacy。

## 配置示例

```dotenv
AGENT_RUNTIME=legacy
PI_RUNTIME_ENABLED=true
PI_WORKER_COMMAND=node
PI_WORKER_SCRIPT=/absolute/path/BigFatFishBot/runtimes/pi/src/main.ts
PI_MAX_CONCURRENT_RUNS=2
```

默认不设置 `PI_RUNTIME_ENABLED`，不会启动 Worker。部署需把 `runtimes/pi` 及 `node_modules` 安装到生产程序目录，Node ≥22.19；本轮未部署。

## 回退

- 管理台 Runtime 页面切回 Legacy；或删除/改写 `state/agent-runtime.json`。
- 不修改数据库；Pi Worker 停止后不影响聊天历史、记忆、人格、Provider。
- 生产回退仍按 D15/管理台备份恢复程序与前端；本轮未动生产。

## 限制

- Worker 仅在 Python 侧做环境隔离，没有 Node 文件系统/网络沙箱；只暴露 RPC 工具，不暴露 Bash/文件工具。
- `PI_MAX_CONCURRENT_RUNS` 已通过受限的 `PI_WORKER_MAX_ACTIVE_RUNS` 环境变量传给 Worker；Python 侧仍有模型并发/预算限制。
- 非流式 Completion 被转换为一次性 Pi 事件流；未实现真正 token 增量流。
- 真实 Provider 的 tool-call 兼容性、Kimi reasoning 字段、网络搜索/来源核验尚需真实/集成测试。
