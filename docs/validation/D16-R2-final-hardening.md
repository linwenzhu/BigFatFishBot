# D16-R2 最终加固验收

审核基线：`5389b4618249e2885ca62c41b257022fd779fdc1`；开发分支 `dsh/d16-pi-runtime`。本轮无真实付费调用、无生产部署、无人物设定修改。

## S200 Core 关闭流程

- 问题：`CoreDirectory.close()` 以 `close_engine=False` 调用各渠道 `CoreService.close`，原先 `AgentRuntime.close` 只在 `close_engine=True` 时执行，Pi Worker 未关闭。
- 修改：`CoreService.close` 无条件关闭本渠道 `AgentRuntime`；`AgentRuntime.close` 幂等；`PiRuntime.close` 幂等并清理握手状态；共享 SillyTavern Engine 仍由 `CoreDirectory` 只关闭一次。
- 测试：`test_dual_channel_core_close_stops_both_pi_workers` 启动两个真实 Node Worker，记录 PID，调用 `CoreDirectory.close`，断言两个 Worker 退出、无 pending RPC、无 callback run、重复 close 无异常。

## S201 Legacy 回退条件

- 新增 `PiFailureStage(startup|handshake|execution|shutdown)` 与 `PiRunResult.failure_stage`。
- 回退仅在：失败阶段 startup/handshake、零模型/工具 attempt、零证据、未授权撤回、非 cancelled/timeout、授权有效、剩余工具额度时发生。
- cancelled/timeout 永不回退；execution failed 保留已有证据；runtime_mode=pi 但 Worker 不可用也进入统一回退/记录，不静默 Legacy。
- 测试：`test_pi_failure_stage_controls_legacy_fallback`（startup/handshake 回退；execution/cancelled/timeout 不回退）、`test_failed_pi_after_model_attempt_does_not_fallback`、`test_pi_unavailable_before_attempt_falls_back`。

## S202 Worker 重启握手

- `PiRuntime` 增加 `initialized_pid`、`worker_generation`、`protocol_version`、`sdk_version`、`validated_at`；握手使用独立 `asyncio.Lock`，身份为 `(pid, bridge.restarts)`。
- 新 PID/generation 必须重新 initialize+health；旧 `_info/_health` 清空；崩溃不继承旧验证；已取消任务不启动 Worker 刷新健康。
- 测试：`test_worker_crash_forces_new_handshake_and_next_task_succeeds` 杀 Worker A，自动启动 Worker B，断言 PID/generation 改变、重新握手、后续 Pi 任务成功。

## S203 健康与统计

- 健康状态：disabled/stopped/starting/ready/degraded/failed；未运行显示 stopped，不显示 ready；`health_updated_at`、`initialized_pid`、`worker_generation`、`active_runs`（Bridge 当前 run）暴露。
- configured/effective/executed：RuntimeControl 提供 configured/effective；Pi 运行记录增加 `executed_runtime=pi`；未关联可信费用显示未知。
- 工具 attempt 修复：Gateway denied 时记录一次；允许的工具由 `Executor` 统一记录 attempt；成功/denied/invalid/timeout 分项。
- 测试：`test_pi_worker_health_and_cleanup` 断言 ready→stopped、SDK/协议/PID/max；RuntimePanel 字段由 Playwright 覆盖。

## S204 整轮预算

- 保留 ModelBudget 三层预算；Pi 模型请求仍经 `AgentRuntime.model_request`；工具规划调用上限沿用 `AGENT_MODEL_LOOPS`，最终人格回复仍由 TurnBudget/ModelBudget 校验；回退不重置额度的逻辑保持。
- R2 当时未新增独立的“最终回复预留”计数器；**该限制已由 D16-R3 的 `TurnExecutionBudget` 实现**（见 R3 验收）。每日金额上限仍未改变，真实统一预算 A/B 仍待验证。

## S205 真实集成

- `tests/test_pi_integration.py` 新增真实 Node Worker + CoreService/Bot/AgentRuntime/ModelBudget/Executor/EvidenceContext/Legacy Engine：
  - `test_pi_runtime_full_bot_path_and_ordinary_chat_stays_legacy`：普通闲聊、确定性时间查询不启动 Worker；复杂计算进入 Pi 并最终回复。
  - `test_dual_channel_core_close_stops_both_pi_workers`：双渠道 Worker 关闭与重复关闭。
- 现有全量继续覆盖双渠道、授权、预算、SillyTavern Native/fallback、三人格、无重复发送。
- 未逐一执行任务书 13 项真实 Provider/网页/手机场景；真实付费验证需另行批准。

## S206 文档与验证

- 更新 D16 设计/验收、PROGRESS、TEST_REPORT 和本文件。
- R2 当时最终验证：Python **460 passed, 2 skipped**；Pi Bridge **28 passed**；Pi Worker **20 passed**；RuntimeControl **19 passed**；ProviderTranscript **20 passed**；Playwright RuntimePanel **4 passed**；Ruff、Worker typecheck、Vue typecheck、Vite build 通过。
- 真实 Provider、真实网页、手机送达和真实付费 A/B 未执行；Pi 默认未启用，生产仍为 Legacy。
- 后续 R3 新增整轮预算与更多握手/集成测试；当前全量见 [D16-R3 验收](D16-R3-release-readiness.md)。
