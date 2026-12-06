# R14 — Pi Agent Runtime 上游调研

## 结论

- 采用 Pi 的底层 Agent SDK `@earendil-works/pi-agent-core`，不接入完整 Coding Agent/TUI。
- 上游锁定 **1.8.0**，源码提交 `0cee95fcf33fa33e59f953e04e23d61ae31ce455`，MIT，Node.js `>=22.19.0`。
- 依赖同时锁定 `@earendil-works/pi-ai` 1.8.0（Agent Core 的模型流/消息协议）和 `@earendil-works/pi-schema` 1.8.0。
- 通过自定义 `streamFn` 接受 Python D15 的 Completion；通过 `AgentTool.execute` 回调 Python Tool Gateway；不自行重写 Agent Loop。

## 上游事实

| 项目 | 值 | 证据 |
|---|---|---|
| 仓库 | `https://github.com/earendil-works/pi` | Git clone |
| 提交 | `0cee95fcf33fa33e59f953e04e23d61ae31ce455` | `git rev-parse HEAD` |
| Agent 包 | `@earendil-works/pi-agent-core` 1.8.0 | `packages/agent/package.json` |
| AI 包 | `@earendil-works/pi-ai` 1.8.0 | package lock |
| 许可证 | MIT | `LICENSE` |
| Node | `>=22.19.0` | package engines |
| 发布包完整性 | `sha512-IPhSF+…` | npm view |

本机环境：Node `26.12.1`、npm `11.20.0`。

## SDK 接口

### Agent / Agent Loop

`packages/agent/src/index.ts` 导出：
- `Agent`：有状态封装，持有 transcript、模型、工具和事件订阅。
- `agentLoop` / `agentLoopContinue` / `runAgentLoop`：低层循环。
- `setDefaultStreamFn`、`streamProxy`。
- `Agent` 构造需要显式 `streamFn`；也可以通过 `setDefaultStreamFn` 安装默认实现。

关键机制：
- `AgentOptions.streamFn` 接收 `Model + TranscriptContext + SimpleStreamOptions`，返回 `AssistantMessageEventStream`；
- `AgentOptions.toolExecution` 支持 `parallel`/`sequential`；
- `beforeToolCall` / `afterToolCall` 钩子可阻止/覆盖工具执行；
- `finishTurn` 可返回 `{action:"end"}` 提前结束，或 `{action:"continue"}` 继续；
- `prepareRequest` 在每次 provider 请求前替换上下文；
- `Agent.cancel()`/AbortSignal 中止；`agent.subscribe` 推送生命周期和工具事件；
- 工具 `execute(toolCallId, params, signal, onUpdate)`，参数按 JSON Schema 校验；
- `AgentMessage` 与 LLM `Message` 分离，`convertToLlm` 可过滤私有/UI-only 消息。

### 流协议

`packages/ai/src/utils/event-stream.ts` 的 `AssistantMessageEventStream` 由 `start`、文本/思考/工具增量和终止事件组成。非流式 Completion 可以转换为：
- `start` → `done`（stop/length）；
- 或 `start` → `toolcall_end` → `done`（toolUse）。

不需要让 D15 立即实现真实流式 API；先做完整响应到事件流的适配，后续再优化增量。

### 工具与上下文

- `AgentTool` 定义 `name/label/description/parameters/execute`。
- `AgentContext` 是 `messages + tools`；工具定义也可以由 transcript 的 system 消息携带。
- 工具结果必须带 `content`，可选 `details/structuredContent/isError`。
- 上下文没有长期数据库概念；Pi 只在单轮任务内持有 `AgentContext`，符合“Pi 不拥有长期记忆”的边界。

## 可直接复用

- Agent Loop、turn 调度、工具调用解析、参数校验、工具结果回传、取消、事件流、`finishTurn` 早停。
- 消息/工具类型和事件协议。
- MIT 许可下的 npm 包及锁文件。

## 必须适配

1. **模型流**：D15 是异步非流式 `Completion`；需转换成 Pi 的 `AssistantMessageEventStream`，并保留 tool call ID、参数、finish reason、usage。
2. **工具执行**：Pi Worker 不能直接执行大肥鱼工具；`execute` 通过 JSON-RPC 请求 Python Tool Gateway，由现有 `Executor`/`Registry` 执行。
3. **模型调用**：Worker 不能持有 Provider Key；`streamFn` 通过 JSON-RPC 调用 Python Model Gateway，最终走 `ModelBudget`。
4. **上下文**：只发送本轮 planner 需要的 system/user/evidence；长期聊天、记忆、剧情仍由 Core 管理。
5. **预算**：Pi 不能自行决定计费；Python 每次模型/工具调用前检查授权、次数和预算。
6. **取消/超时**：Python 侧 `asyncio.timeout` + `agent.cancel`；Worker AbortSignal。
7. **并发**：一个常驻 Worker 内按 `run_id` 隔离任务；不能复用可变 Agent 状态给不同用户。
8. **工具权限**：Worker 只收到本轮白名单；Python Tool Gateway 仍做二次检查。

## 阻塞与风险

- 当前未验证真实 D15 Provider 的 tool call 兼容性；首个候选只用 Fake Model/离线工具。
- Pi 的 `AssistantMessage` 需要 provider/model/api/usage/timestamp 等字段；非流式结果要补全合法值。
- Pi 1.8.0 的 `Agent` 对工具参数 Schema 校验依赖 `pi-schema`；复杂参数需真实测试。
- 双向 stdio 必须支持 Worker→Python 的并发请求，否则 tool/model 回调会死锁。
- 不引入完整 Coding Agent、Bash、文件系统或公网监听。

## 本轮选择

采用 `Python Core + Pi Worker + 双向 JSON-RPC over stdio`。默认 Legacy；Pi 仅在显式启用/切换后用于需要工具规划的任务。普通闲聊不新增 Agent 请求。最终人格回复仍由现有 SillyTavern/Legacy 引擎完成。
