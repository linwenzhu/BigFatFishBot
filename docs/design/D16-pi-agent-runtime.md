# D16 — Pi Agent Runtime 设计

## 架构选择

`Python Core + Pi Agent Worker + 双向 JSON-RPC over stdio`。

- Pi 只替代**工具规划与执行循环**，不替代身份、权限、记忆、人格、渠道、Provider 或最终回复。
- 普通闲聊不进入 Pi；确定性工具保留直接执行；只有现有 `Route.plan` 的复杂任务由 Pi 规划。
- 默认 Legacy；Pi 需显式启用并切换。
- Pi Worker 不持有 API Key，不访问数据库，不直接访问供应商；所有能力和数据都通过 Python Gateway。

## 边界

| 层 | 负责 | 不负责 |
|---|---|---|
| Python Core | 用户/渠道/人格/记忆/剧情、预算、权限、工具执行、证据、最终回复 | Agent 工具循环 |
| Pi Worker | 真实 Pi Agent Core 的 turn/tool 调度、事件、取消 | 数据持久化、凭证、权限、业务规则 |
| Model Gateway | 把 Pi 模型请求转给 D15 Provider/ModelBudget | 独立计费或密钥 |
| Tool Gateway | 把 Pi 工具调用转给现有 Registry/Executor | 自行扩大工具权限 |
| SillyTavern/Legacy | 人格提示词和最终回复 | 工具规划 |

## 目录

```
runtimes/pi/                 # 固定 Pi 1.8.0 的 Node Worker
src/bigfatfish/agent/
  bridge.py                  # 双向 JSON-RPC/进程监督
  pi_runtime.py              # Python Pi 适配、消息/完成转换、状态
  runtime.py                 # Legacy/Pi 选择与 pi_plan
src/bigfatfish/unified/
  admin.py                   # /runtime、runtime_switch
web/src/RuntimePanel.vue     # 管理台
```

## 协议

- 一行一个 JSON-RPC 2.0 对象；stdout 只承载协议，stderr 只承载日志。
- Python→Worker：`worker.initialize`、`worker.health`、`agent.run`、`agent.cancel`、`worker.shutdown`。
- Worker→Python：`model.complete`、`tool.execute`、`agent.event`。
- 单个 Worker 常驻，多 `run_id` 隔离；`agent.run` 等待期间，Reader 必须继续分发 `model.complete`/`tool.execute`，避免死锁。
- 超时、崩溃、非法消息和 Worker 退出都必须使当前 run 失败，不执行任意代码。

### agent.run

```json
{
  "run_id": "turn-...",
  "messages": [{"role":"system","content":"..."},{"role":"user","content":"..."}],
  "tools": [{"name":"calculator","label":"calculator","description":"...","parameters":{}}],
  "max_tokens": 384,
  "limits": {"max_model_calls":2,"max_tool_calls":4,"timeout_ms":25000}
}
```

### 模型/工具结果

- `model.complete` 返回 `{text,tool_calls,usage,model,finish_reason}`；错误返回 `{error}`。
- `tool.execute` 参数为 `{run_id,tool_call_id,name,arguments}`；结果 `{content,details,is_error}`。
- Worker 不信任参数；Python 仍做工具白名单、参数 schema、用户/人格/预算二次检查。

## Model Gateway

- 每次模型调用由 `AgentRuntime.model_request()` 执行：授权检查、Provider 快照、`ModelBudget`、用量记录。
- Pi 的消息在 Python 转成 Chat Completions：system/user 文本、assistant 文本+tool_calls、toolResult→tool。Thinking 内容丢弃，不进入历史/日志/质量。
- 工具调用 ID、参数 JSON、finish reason 和实际模型 ID 都保留并校验。
- 本轮 `max_model_calls` 不得超过现有 `AGENT_MODEL_LOOPS`；最终人格回复的预算不被 Pi 单独绕过。

## Tool Gateway

- 首批白名单：`calculator`、`datetime`、`memory_search`、`persona_knowledge`、`web_search`、`read_url`。
- Pi 只收到本轮 `options` 的白名单；Python `invoke` 继续执行现有 `Registry`/`Executor`，并负责网络限额、记忆隔离、内容保护和证据。
- 禁止 Bash/Shell/任意文件/系统操作；工具结果仍是现有 `EvidenceContext` 数据。
- 工具调用次数由 `Context.remaining` 强制；不靠提示词。

## 运行模式

- **A 普通闲聊**：不进入 Pi。
- **B 确定性工具**：现有直接执行，不增加规划调用。
- **C Agent 任务**：现有 `Route.plan` 为真时，若 Runtime=Pi 且 Worker 可用，Pi 规划并调用工具；最终回复仍走人格引擎。
- 如果 Pi 在**任何付费调用/工具执行前**不可用，允许回退 Legacy；一旦发生调用，不无条件重跑，避免重复扣费。

## 预算、超时与并发

- 复用 `AGENT_MODEL_LOOPS`、`AGENT_TOOL_CALLS`、`AGENT_TIMEOUT`；新增 Pi Worker 并发上限。
- 串行工具执行优先；并行后续评估。
- Python `asyncio.timeout` + Worker AbortSignal；Worker 崩溃后当前 run 失败，下一次可按需重启。
- 一个 Worker 内部按 `run_id` 隔离；不同用户/渠道不复用可变会话。

## 管理台与切换

- 新增 `Agent Runtime` 页面：当前 Runtime、Legacy/Pi 可用、Worker PID/状态、最近运行、模型/工具次数、耗时、错误。
- 切换走现有登录、CSRF、确认和审计；有在途任务时拒绝；写私有 `agent-runtime.json`，Core 重启后恢复。
- 默认 Legacy；Pi 不可用/脚本缺失时禁止切换。
- 运行记录不保存私聊正文、隐藏推理或密钥。

## 发布与回退

- Pi 代码/依赖默认不启用；生产配置需显式 `PI_RUNTIME_ENABLED`/脚本路径。
- 回退：管理台切回 Legacy，或恢复 `agent-runtime.json`；无需改数据库。
- 不自动发布、不自动启用 Pi。

## R1–R7 落地补充

- **生命周期**：`_RunContext` 持有 run 状态、回调任务和单调 deadline；统一 `_terminate_run` 处理用户取消、Python/Worker 超时、Worker 崩溃和 Bridge/Core 关闭。终止后迟到回调拒绝，不重试、不退款。
- **状态**：Python 与 Worker 统一 `completed|failed|timeout|cancelled`；模型/工具 attempt 在调用前计数。Legacy fallback 只在未 attempt、无证据、授权有效且仍有剩余额度时允许。
- **Provider transcript**：每轮冻结 ModelSnapshot/profile/adapter/capabilities/rates；仅从可信 Completion 捕获 Kimi `tool_reasoning`，按已验证 tool_call_id 恢复为 `reasoning_content`；不持久化、不进入日志/UI。
- **RuntimeControl**：两渠道共享 `agent-runtime.json`，稳定排序获取 gate，检查空闲，Pi 先完成 initialize/health/版本/能力校验，写文件成功后再更新内存；admin 复用现有确认/审计。
- **Worker 资源**：健康状态暴露 SDK/协议/PID/active/max/restarts/error；`PI_MAX_CONCURRENT_RUNS` 通过受限环境变量传至每个 Worker；Core 关闭两个 Worker。
- **管理台**：configured vs effective、fallback、Worker 健康、指标、费用（仅可信来源）、事件轨迹、刷新和重新登录；只渲染安全元数据。
- **真实链路**：新增真实 Node Worker + Fake Provider + Core Bot/Executor/Engine 的集成测试；普通闲聊和确定性工具不启动 Worker。

## R3 发布前加固

- Worker 握手：严格 protocol/SDK/能力/health 校验，`_starting` try/finally，PID/generation 绑定，取消先于 health，崩溃不自动拉起。
- 整轮预算：`TurnExecutionBudget` 由 Bot 每轮创建，原生搜索/规划/最终回复共享；`AGENT_TURN_TOTAL_REQUESTS=4`、最终预留 1；保留 ModelBudget 每日三层限制。
- 运行记录：configured/executed/fallback/failure_stage/tool_success 进入 Pi 状态与 Legacy 回退记录。
- 仍有 S209 用例 B/C/E 与真实 Provider/手机验收未完成，见 release-readiness。
