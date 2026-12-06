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
| Python 全量 | **404 passed, 2 skipped** |
| Pi Bridge 专项 | **22 passed** |
| Pi Worker 专项 | **20 passed** |
| Worker TypeScript | `tsc --noEmit` 通过 |
| Web | Vite build 通过（RuntimePanel 2.98 kB） |
| End-to-end smoke | 真实 Node Pi Worker + Python fake model/tool：2 model calls + 1 tool call，事件/结果正确 |
| Ruff | lint/format 通过 |

Pi Worker 覆盖：单次文本、一次工具、连续两次工具、工具结果回传、工具错误/未知工具、模型错误、length、初始 toolResult、并发 run、超时、取消、模型/工具次数上限、无 API Key 启动/健康、非法方法/参数、重复 run_id/shutdown。

Bridge 覆盖：并发 model/tool 请求、事件、超时/迟到响应、Worker 崩溃/重启、取消、非法/超大/非对象消息、环境变量隔离、stderr、启动失败。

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
