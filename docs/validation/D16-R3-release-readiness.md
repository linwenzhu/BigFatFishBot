# D16-R3 发布前验收

审核基线：`bc629e7977b6b1f726a086003e2931ec8b563c1a`；分支 `dsh/d16-pi-runtime`。无真实付费调用、无生产部署、无人物设定修改。

## S207 Worker 握手与健康

| 项 | 结果 |
|---|---|
| `_starting` | `validate` 的启动/初始化/health 全流程置于 try/finally；成功、缓存、失败、取消都清除 |
| 统一握手 | `validate_handshake` 严格校验 protocol 1.0、Pi Agent Core/AI 1.8.0、SDK pin、model/tool/cancel RPC、health ok/initialized/shutting_down；缺字段拒绝 |
| 身份绑定 | 握手绑定 PID/generation；握手后再次确认进程未变更；`force=True` 绕过缓存 |
| 取消后健康 | 先传播 `CancelledError`；任务后的健康查询只针对仍存活的已绑定 Worker，不用 health 自动拉起新进程 |
| 测试 | [test_pi_runtime.py](tests/test_pi_runtime.py) 42 passed：连续 validate、三次任务、初始化异常、取消握手、Worker 退出、不同协议、force 验证等 |

## S208 整轮预算

- 新增 `TurnExecutionBudget`，由 Bot 每轮创建一次，显式传给 AgentRuntime、原生搜索、Legacy/Pi 规划和 ConversationEngine。
- 新增 `AGENT_TURN_TOTAL_REQUESTS=4`、`AGENT_TURN_FINAL_RESERVED_REQUESTS=1`；未改变每日金额上限。
- 请求前校验授权/取消→Token 上界→费用上界→整轮额度→预留→现有 ModelBudget→记录实际；失败 attempt 保留。
- 工具规划不能消耗最终回复保留请求；无法保留时停止规划并使用已有证据；Pi/Legacy/SillyTavern fallback 不重置预算。
- 测试：[test_turn_execution_budget.py](tests/test_turn_execution_budget.py) 14 passed，覆盖总上限、最终预留、Token/费用、用户/渠道/共享每日额度、失败保留、Pi/ST fallback、普通聊天次数不变。所有 Provider 为 fake。

## S209 集成

已新增：

- `test_full_api_message_flow_uses_real_pi_two_tools_and_receipt`：真实 `/v2/messages` → CoreDirectory/CoreService → 真实 Node Pi Worker → Fake Provider 两次工具调用 → Executor → 最终人格回复 → reply/receipt；校验工具名/参数/证据/账本/重复 message_id 不重复执行。
- `test_pi_runtime_full_bot_path_and_ordinary_chat_stays_legacy`：普通闲聊、确定性时间不启动 Pi；复杂计算进入 Pi。
- `test_dual_channel_core_close_stops_both_pi_workers`：双渠道真实 Worker 关闭、无残留 RPC/callback、重复关闭。
- S207/S208 中的预算、取消、握手测试。

**未完成**：未新增用例 B 授权撤回、用例 C 双渠道 Pi 并发、用例 E SillyTavern Native/fallback 工具证据注入的独立测试；用例 D 采用 S208 的 Fake Provider 预算测试，未走 `/v2/messages` HTTP 路径。不得宣称这四项已全部通过。

## S210 Runtime 记录

- Pi 运行记录增加 `configured_runtime`、`executed_runtime`、`fallback`、`fallback_reason`、`failure_stage`、`tool_success_count`。
- Legacy 回退使用 `record_legacy` 产生 `executed_runtime=legacy, fallback=true` 记录，包含 evidence 计数；RuntimePanel 显示执行路径/回退标签。
- 健康状态与 PID/generation 绑定；UI 继续只展示安全元数据。

## S211 验证

- Python 全量：**515 passed, 2 skipped**
- Pi Worker：**20 passed**
- Pi Bridge：**31 passed**
- RuntimeControl：**19 passed**
- ProviderTranscript：**20 passed**
- Playwright RuntimePanel：**4 passed**
- Ruff lint/format、Worker TypeScript、Vue typecheck、Vite build：通过

## 未完成 / 风险

- S209 用例 B/C/E 未完成；D 未走完整 HTTP 路径。
- 未做真实付费 Provider、真实网页、手机送达、真实付费 A/B。
- Playwright 使用 mock API；旧 `admin.spec.ts` 登录文案未更新。
- 生产未部署，Pi 未启用；默认 Legacy。
