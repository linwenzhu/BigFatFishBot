# D16-P 候选发布与真实模型验收

候选 commit：`d1ad2364967d810234f0da02cf7356abb2ea26b6`（`dsh/d16-pi-runtime`）。本轮完成候选配置、离线验收和真实验收执行器；**真实付费模型矩阵未执行**，等待用户单独批准。

## S221 发布配置

- 首次候选：`AGENT_RUNTIME=legacy`、`PI_RUNTIME_ENABLED=true`、`PI_WORKER_COMMAND=/opt/homebrew/bin/node`、`PI_WORKER_SCRIPT=<candidate>/runtimes/pi/src/main.ts`。
- Worker 采用 `npm ci` + `npm run typecheck` + `npm test`；没有 build 命令，不依赖 `dist`；Pi Agent Core/AI 固定 1.8.0。
- 回退：停止使用 Pi 不等于立即结束空闲 Worker；Core 正常关闭必须回收全部 Worker、pending RPC 和 callback task。已更新 [发布回滚文档](../deployment/D16-release-and-rollback.md)。

### S221 健康超时与 watcher

- `health_existing` 将 `asyncio.wait_for` 的 `TimeoutError` 转为 `BridgeTimeout`，清理 pending，不调用 `_ensure_ready`。
- 新增 `test_health_existing_timeout_is_typed_and_cleans_pending`：真实存活 Worker 上模拟不响应，断言 typed timeout、pending=0、无重启。
- Agent 授权 watcher 捕获 `authorized()` 异常并取消 Agent，不再静默失效。

## S222 SillyTavern 离线集成

新增 [test_pi_sillytavern_evidence.py](../../tests/test_pi_sillytavern_evidence.py)：

- `test_pi_evidence_enters_native_sillytavern_prompt_exactly_once`
- `test_pi_evidence_enters_legacy_fallback_once_without_replanning`

真实 Node Pi Worker + Fake Provider + `Bot`/`AgentRuntime`/`Executor` + 实际 `SillyTavernEngine` 请求/`NativePromptFixture`（D15 既有测试夹具，替代浏览器 PromptManager）：

- calculator 与 datetime 各执行一次，结果 106.25 / 现实时间；EvidenceContext 包含两条证据。
- 最终 Native 或既有 Legacy fallback 提示词中每条证据恰出现一次；人格核心/口吻/关系/场景/世界书/时间上下文保留。
- 不含 run_id、JSON-RPC 方法、tool_call_id 或 Worker 私有事件；不重复规划；model_daily 总计 3 次请求。

补充的授权/并发测试：

- `test_consent_withdrawal_cancels_agent_before_final_reply`
- `test_consent_withdrawal_between_planning_rounds_stops_second_tool`
- `test_consent_withdrawal_cancels_running_tool`
- `test_cancelling_one_channel_does_not_stop_the_other`
- `test_dual_channel_pi_workers_are_isolated`（含单 Worker 崩溃隔离、关闭回收）

## S223 隔离候选环境

已准备（不启动 QQ/iLink 消息消费）：

```text
~/Library/Application Support/BigFatFishBot-D16/d1ad2364967d810234f0da02cf7356abb2ea26b6
  app -> reviewed worktree
  admin-dist -> reviewed web/dist
  state/ roles/ logs/ backups/
  candidate.env
```

只读检查结果：

- Python：候选 `.venv/bin/python` 可导入 `bigfatfish`、`httpx`。
- Node：`/opt/homebrew/bin/node` v26.12.1（>=22.19）。
- Pi SDK：`@earendil-works/pi-agent-core` 1.8.0、`pi-ai` 1.8.0。
- Worker：`runtimes/pi/src/main.ts` 存在；`npm test` 20 passed，typecheck 通过。
- 管理台：`web/dist/index.html` 存在。
- `candidate.env`：`AGENT_RUNTIME=legacy`，Pi 能力已配置但未启用；独立端口 `18881`。
- 未启动第二套 QQ/iLink 消费服务；未复制生产数据库或角色卡。

## S224 真实验收执行器

[scripts/d16_pi_provider_acceptance.py](../../scripts/d16_pi_provider_acceptance.py) 已从 dry-run 扩展为可执行器：

- 默认 dry-run，不导入 Provider/HTTP/密钥层。
- 付费运行必须同时提供 `--approve-paid`、正的 `--max-paid-micros`、正的 `--max-requests`、存在的 `--env-file`。
- 使用 `ModelControl` 读取当前有效 profile，校验 Provider/模型/费率/工具能力；不硬编码 Key、不自动切换 Provider、不打印 Key。
- 复用 `Bot`、`AgentRuntime`、真实 Pi Worker、`ModelBudget`、Executor；每次请求受每日/整轮预算约束；达到额度停止。
- 输出每个场景的 provider/model、请求/Token/费用、工具调用、Runtime、fallback、成功/错误；支持 `--result-file`。
- 未执行任何付费请求。

## S225 真实模型矩阵

| 场景 | 状态 |
|---|---|
| A 普通聊天不启动 Pi | **未执行**（待付费批准） |
| B 单次 calculator | **未执行** |
| C calculator + datetime | **未执行** |
| D 公开网页检索与证据 | **未执行** |
| E 工具错误及整轮预算 | **未执行** |
| F Pi 证据进入 SillyTavern 最终回复 | 离线覆盖；真实模型 **未执行** |

执行前需用户明确批准 Provider、模型 ID、最大费用和最大请求数；不得以本轮离线测试冒充真实模型通过。

## S226 发布前验收

- 候选环境：已准备，未部署。
- Python 全量：**532 passed, 4 skipped**。
- Pi Worker：20 passed；TypeScript 通过。
- Pi Bridge：31 passed；RuntimeControl：20 passed；ProviderTranscript：20 passed；TurnExecutionBudget：14 passed。
- Playwright：**11 passed**（6 mock admin + 1 real-backend + 4 mock Runtime）。
- Ruff lint/format、Vue typecheck、Vite build：通过。
- 真实付费、真实手机送达、生产 launchctl 切换未执行；生产仍为 Legacy。

## 发布批准状态

**未批准生产发布。** 需先完成 S225 真实模型矩阵、双渠道手机验收，并处理生产 launchd PATH/Worker 安装；本轮不部署。

## 真实模型验收执行记录（用户批准 1 USD）

用户在本轮明确批准：AIHubMix Mistral 验收总费用硬上限 `1000000` microUSD，最多 20 次请求，仅隔离候选、合成输入，不部署生产。实际执行使用既有 profile `mistral-large-3`（provider `aihubmix`），不修改生产模型选择文件（生产 active 仍为 Kimi）。未打印 API Key。

### 已执行

| 场景 | 请求 | 输入/输出 Token | 估算费用 | Tool 结果 |
|---|---:|---:|---:|---|
| A 普通聊天（不进入 Pi） | 1 | 592 / 11 | 313 micro | 未启动 Pi |
| B calculator | 2 | 1,443 / 127 | 2,279 micro | `calculator` 1 次成功 |
| C calculator + datetime | 3 | 2,102 / 275 | 1,464 micro | `calculator`、`datetime` 各 1 次成功 |

- 实际执行 Runtime：A 为 Legacy；B/C 为 Pi，configured=pi、executed=pi、fallback=false。
- 已接受结果 A/B/C 合计：**6 次请求**、输入 **4,137**、输出 **413**、估算 **4,056 microUSD**（约 0.0041 USD）。
- **所有真实付费尝试合计**（包含未纳入矩阵的探索性 D/E/F 请求）：**18 次请求**、估算 **12,265 microUSD**（约 0.0123 USD），仍远低于 1 USD 硬上限；未发生重试风暴。
- 已接受 A/B/C 与探索性请求的账本差异必须在最终报告中保留，不能用 A/B/C 的 6 次覆盖全部付费尝试。
- 工具名称与成功次数来自真实 `PiRunResult` 事件；最终回复均成功。
- 供应商可能按不同口径计费，以上为本项目费率估算，不是供应商账单。

### 未执行（不得标记通过）

- D：实际 web_search 与来源处理未执行；需要单独确认搜索 Provider 和费用。
- E：工具错误/整轮预算真实付费场景未执行；由离线 Fake Provider 预算测试覆盖。
- F：真实 SillyTavern 浏览器 PromptManager 未执行；Pi 证据进入 ST 的离线集成已通过。
- 真实手机 QQ/微信送达、生产 launchd 切换、S226 状态迁移/回滚演练未执行。

### 真实模型执行器

`scripts/d16_pi_provider_acceptance.py` 已支持：

- 默认 dry-run，不导入 Provider/HTTP/密钥层。
- `--approve-paid` + 正数 `--max-paid-micros` + 正数 `--max-requests` + 存在 `--env-file` 才允许真实调用。
- 使用现有 ModelControl/ModelBudget/Bot/AgentRuntime/真实 Pi Worker/Executor；选择既有 profile 不修改生产选择文件。
- 达到请求/费用上限停止，失败不返还，报告请求/Token/费用/工具/Runtime/fallback。
- 拒绝无可信费率、无 Worker/Node 或超出总额的配置。

### 发布批准状态

仍为 **未批准生产部署**：真实 D/E/F、手机验收、生产迁移/回滚演练尚未完成；生产当前 Legacy，未部署候选。
