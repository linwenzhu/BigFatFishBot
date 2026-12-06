# D16-P DeepSeek Flash 最终收尾签核

基线 `3786a70`；代码提交 `d4c82c468ba6fc112ea676eb4995d845bd3496f1`；固定工件 `d4c82c468ba6fc112ea676eb4995d845bd3496f1`；验收/部署工具 `f14296660d6cdf38ba32cad96c152a68e775ce54`；构建脚本 `1bc31fa79b41147429c3ffec044b53ef1876c3d7`。生产未部署、未重启、Pi 未启用、生产模型未修改、Kimi 历史 F FAIL 保留。

## S256 模型与预算

- 生产实际状态（用户 2026-12-06 切换，DSH 仅只读核实）：`model-selection.json` `active=deepseek`、`previous=kimi`；运行中服务 `/v2/admin/models` 返回 `active=deepseek`；解析为 `provider=deepseek`、`model=deepseek-flash`、`api.deepseek.com`。DSH 未修改生产配置、未发真实请求。
- 隔离核实复用现有 D15 DeepSeek legacy profile：`provider=deepseek`、`profile=deepseek`、`model_id=deepseek-flash`、endpoint `https://api.deepseek.com`、`function_calling=true`、thinking 关闭、usage 解析正常；费率 300,000/1,200,000 microUSD per M。未把 `deepseek_rest` 搜索服务当模型身份，未改全局 active profile。
- 用户批准后登记独立 `deepseek-r1` 子授权：6 次 attempt / 50,000 microUSD（0.05 USD），从原 1 USD 总额扣除；CLI 只能收紧，不能扩大。
- 全局账本：此前 44 次/179,259；本轮 DeepSeek F 后 **47 次/180,063 microUSD**，剩余 **819,937 / 7 次**；`deepseek-r1` 剩余 3 次/49,196；Kimi `kimi-r2` 剩余 1 次（未再用）；搜索 `search-r1` 剩余 2 次。
- 未发 Kimi 或真实搜索请求。

## S257 重复工具修复（业务代码）

- `AgentRuntime.pi_plan` 的 `tool_execute` 增加**同一 run 内**完全相同成功调用的抑制：canonical 工具名 + 规范化参数（sort_keys、紧凑 JSON）；只读工具白名单；失败/超时不缓存（允许明确重试）；不同参数、不同 run、不同用户/渠道均重新执行；并发相同请求合并到 in-flight，不重复执行。
- 保留可追踪证据：`pi_tool_duplicate_suppressed` 日志（仅工具名/短 run 前缀）与 `EvidenceContext.tool_duplicate_suppressed`；请求次数与实际执行次数分别记录。
- 离线验证：
  - 单元：同 run 重复执行一次、不同参数执行、失败重试执行、跨 run 不共享缓存、并发合并（`tests/test_pi_runtime.py`）。
  - **真实 Native PromptManager + Fake Provider**：3 个请求（calculator×2 + datetime）仅 2 次实际执行，`tool_daily` calculator=1/datetime=1，最终提示证据各一次；`tests/test_sillytavern_native_real.py` **3 passed**（项目 venv + 显式 Chromium）。
- 业务代码变更 → 重建固定工件 `d4c82c468ba6fc112ea676eb4995d845bd3496f1`（`git archive` + 锁定依赖 + MANIFEST/ARTIFACT，只读），S238 迁移/回滚演练复跑 **234 断言 PASS**（新工件 `d4c82c468ba6fc112ea676eb4995d845bd3496f1`）（QQ 8055→8070、iLink 2386→2404）。

## S258 DeepSeek Flash 独立 F（已批准，一次）

命令：`--profile deepseek --approve-paid --max-paid-micros 50000 --max-requests 6 --scenario F`。

结果 **PASS（exit 0）**：

- 实际 `provider=deepseek`、`model=deepseek-flash`；`executed_runtime=pi`；实际引擎 `sillytavern`（真实 Native，非 fallback）。
- 工具：calculator→datetime 顺序；第二次规划读取第一步结果；`calculator=106.25`、真实 datetime。
- 请求 2 次 = 实际执行 2 次，无重复执行；证据各一次；无协议泄漏；无旧 run 污染。
- 回执 204 accepted 且幂等、只领取一次、重复提交稳定、`turns=1`、任务 completed。
- 3 次模型调用（2 planning + 1 final），804 microUSD；DeepSeek 子授权由 6→3 剩余。
- **仅证明 DeepSeek Flash + 该 Native 组合通过，不覆盖 Kimi 历史 F FAIL；Kimi 生产启用 Pi 仍需独立接受模型风险。**

## S259 部署修复与隔离演练

- **权威数据库**：从实际 `D14/state/dual.json` 解析 QQ `D11/f7b6e9e/qq/core/bot.sqlite3`、iLink `D11/f7b6e9e/wechat/bot.sqlite3`；严格只读打开，拒绝缺失/符号链接/自动创建；校验 schema v11、integrity、foreign_key、表集合、行数与 identity 摘要。
- **备份**：SQLite backup API 到唯一目录，`journal_mode=DELETE` 去除 WAL sidecar，逐库核对 integrity/fk/行数；权限 0600；实跑 PASS（QQ/iLink 各一份）。
- **排空**：新增 `scripts/d16_drain.py`；适配器是唯一投递路径，采用有界维护窗口（停适配器→只读轮询 pending/processing、undelivered、uncommitted→超时自动重启适配器）；成功/超时回滚单测 **3 passed**；对候选备份实跑 `empty=true` exit 0。
- **preflight**：真实读取生产 plist/services/dual/core.env/selection，生成独立 staging 的 services/dual/launchd；校验 ProgramArguments 路径、DATA_DIR、Worker、初始 `AGENT_RUNTIME=legacy`、`PI_RUNTIME_ENABLED=true`、共享选择非 Pi；**隔离复制两个权威库启动候选 Core（127.0.0.1:18899），`/v2/admin/runtime active=legacy` PASS**。
- 冻结 app 由构建脚本剔除全部 `d16_*` 验收/运维脚本（MANIFEST 仅运行代码），工具从 Git 工具 SHA 加载；复跑 preflight PASS 与 S238 234 断言 PASS。Runbook 已更新为真实 DB 路径、排空脚本、备份、切换/回滚/健康断言命令。

## S260 回归与发布申请

```text
Python: 546 passed, 6 skipped
S241/Native: 3 passed（项目 venv + 显式 Chromium；标准 venv skip）
S238: 234 断言 PASS（新工件 8610475）
S237 HTTP: 8 passed（含跳过必测/拒绝 E 负控制）
Ledger: 13 passed
Drain: 3 passed；Preflight: 2 passed + 1 skip（冻结工件内无验收脚本）
Worker 20；Playwright 11；Ruff/format、tsc、Vue typecheck、Vite build 通过
Preflight: PASS（真实 Legacy 探测）；Drain drill: PASS
```

- 历史通过保留：真实 DF PASS（3786a70 工具链）、Kimi A/B/C 通过、Kimi 独立 F FAIL（重复 calculator 3 次，未改写）。
- 工件 SHA `d4c82c468ba6fc112ea676eb4995d845bd3496f1`；验收/工具 SHA `f14296660d6cdf38ba32cad96c152a68e775ce54`（本轮部署工具提交）；生产未执行任何写操作。
- **受限 Legacy 发布申请**：初始 Legacy、Pi 不启用、生产 Kimi 不变；候选/备份/排空/preflight/回滚证据就绪，需用户批准切换与双渠道手机验收。
- **完整 Pi 启用：仍不批准直接执行**。当前生产模型已是 DeepSeek Flash，S258 F PASS 与历史 DF PASS 覆盖该模型组合；但 Pi 启用属独立上线批准事项，且若回退到 Kimi，历史 F FAIL 风险重新适用。需用户明确批准“生产 Pi + DeepSeek Flash”及双渠道手机验收后方可执行。
