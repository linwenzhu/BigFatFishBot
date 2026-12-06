# D16-P-R1 生产发布前最后验收

基线：`b08fe212c9652392f735515ea7dc23e90baaea99`；执行分支 `dsh/d16-pi-runtime`。生产未部署、未重启，Pi 未启用。

## S231 验收执行器

已实现 `scripts/d16_acceptance_ledger.py`（SQLite 持久账本）并接入 `scripts/d16_pi_provider_acceptance.py`：

- 历史账本：18 次、12,265 microUSD；新的硬上限 1,000,000 microUSD、20 次请求；历史汇总以 `historical_aggregate` 单条保留，不伪造逐次明细。
- `attempt_id` 预留/结算、跨进程 `BEGIN IMMEDIATE`、失败保留全额预留、并发不超卖、重启可读；未结算不会自动退还。
- `LedgerModel` 在每次供应商调用前按输入/输出上界和可信费率预留，失败记账，结算不超预留。
- 单元测试 `tests/test_d16_acceptance_ledger.py` 5 passed：历史累计、并发、失败不返还、跨进程持久、包装器预留/结算。
- **未完成**：真实执行器仍走直接 `Bot.chat`，尚未改为隔离 CoreService + `/v2/messages` + receipt；旧 run 污染/HTTP receipt 的集成测试未完成。S231 不能标记完全通过。

## S232 Kimi

用户批准新的 Kimi 账本 20 请求 / 987,735 microUSD；实际 A 普通 1 请求、B calculator 3 请求、C 顺序双工具 3 请求，工具成功且无 fallback；Kimi 账本共 10 请求/26,386 microUSD（含一次 B 的 `turn_cost_limit` 失败保留）。D/E/F 未执行。详见 [Kimi 计划](D16-P-R1-kimi-plan.md)。

## S233 搜索与 SillyTavern

- 只读配置：搜索启用、Provider `deepseek_rest`、rest 日预算 100000 micro；SillyTavern URL `http://127.0.0.1:18755`，当前人格引擎对 `ace_taffy`/`shen_jianwei` 配置为 `sillytavern`。
- 离线：`test_pi_sillytavern_evidence.py` 2 passed（Native 请求/组装夹具 + Legacy fallback；证据一次、角色/世界/时间保留、无协议泄漏）。
- **未完成**：真实搜索、真实 PromptManager Native、来源 URL 的在线验收；没有使用无授权付费搜索，也不把 fixture 标为 Native 实测。

## S234 数据迁移与回滚演练（PASS）

- 已用 SQLite backup API 从生产 D11 源只读备份 QQ/iLink 数据库到隔离候选：
  - `qq-bot.sqlite3`：2,121,728 bytes，integrity ok，user_version 11，50 表
  - `ilink-bot.sqlite3`：897,024 bytes，integrity ok，user_version 11，49 表
  - 备份权限 0600；未上传、未覆盖生产。
- 2026-12-06 已完成完整“旧程序（实际 D14 app）读取→候选迁移→候选隔离 HTTP 合成消息/outbox/receipt/去重→旧程序回滚读取新记录”演练。两渠道 schema 摘要不变、全表旧行只增不减、`integrity_check=ok`、外键违规 0、重放同一 `message_id` 无重复、冲突 409；无 schema 差异，因此不需要反向迁移，也未用旧备份覆盖新行。234 项断言全部通过，命令退出码 0。
- 限制：DemoModel 非真实 Provider，未启动真实适配器/手机收件；有限视角 `shen_jianwei` 因私有剧情库未进入 HTTP 运行时，仅做旧/候选解析兼容；工作树当时有并发未提交改动，发布前应以固定提交重跑。证据：[S238 演练](D16-S238-migration-rollback-drill.md) · [JSON](D16-S238-migration-rollback-drill.json) · [脚本](../../scripts/s238_migration_rollback_drill.py)。

## S235 Runbook

已新增 [D16-P Runbook](../deployment/D16-P-runbook.md)，使用实际 label/路径、候选固定安装要求、停止/排空/备份/启动/回滚命令；**全部未执行**。

## S236 回归

- Python：`532 passed, 4 skipped`
- Worker：20 passed；TypeScript 通过
- Bridge：32 passed；RuntimeControl 20；ProviderTranscript 20；Budget 14
- Playwright：11 passed（6 mock admin + 1 real backend + 4 mock Runtime）
- Ruff lint/format、Vue typecheck、Vite build 通过
- 新增 `tests/test_d16_acceptance_ledger.py` 5 passed

## 发布门槛

| 门槛 | 状态 |
|---|---|
| 验收脚本预算/正确性 | **部分**：账本 5 项通过；HTTP Core/receipt/旧 run 测试未完成 |
| 当前生产模型 Kimi 工具能力真实验证 | A/B/C 通过；D/E/F 未执行 |
| 搜索/真实 Native | **未执行** |
| 迁移/无损回滚演练 | **未通过**：只完成一致性备份 |
| 候选固定且 runbook 可执行 | Runbook 已写；候选仍为 worktree symlink，未固定安装 |
| 全量回归 | 通过 516/2 |

**发布状态：未批准。** 生产未部署，Pi 未启用，未修改人格。真实搜索/手机/生产切换需另行批准；Kimi A/B/C 已完成。
