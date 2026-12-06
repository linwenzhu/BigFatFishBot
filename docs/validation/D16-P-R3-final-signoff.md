# D16-P-R3 最终发布签核

基线：`e9f4a03d49d49043a5635393ffbd3e7223469cfd`；执行分支 `dsh/d16-pi-runtime`。生产未部署、未重启、Pi 未启用。

## S245 全局账本与 overrun

**已实际修复源码**（不再是报告声明）：

- `scripts/d16_acceptance_ledger.py` 改为**固定全局账本 + 子授权**：同一 SQLite 中 `approval` 与 `attempt` 共库；全局上限 1,000,000 microUSD，所有 approval 的 settled/failed/reserved/overrun/unknown 都累计。
- 固定历史种子只导入一次：Mistral 18 次/12,265 + Kimi 10 次/26,386 = **28 次/38,651 micro**；缺失逐次明细保留汇总，不伪造。
- `BEGIN IMMEDIATE` 原子检查全局与子授权金额/次数；provider/profile/model 必须匹配预登记；失败/取消/崩溃保留预留；并发不超卖。
- **取消 `min(actual,reserved)`**：实际费用超预留时提交真实费用、状态 `overrun`、全局 `frozen=1`，随后抛 `LedgerOverrun`；后续所有付费预留拒绝。缺失 usage/不可信费率保留预留并冻结，不按零结算。
- 新增 7 项账本测试：历史幂等、跨 approval 累计、scope 不匹配、并发、overrun 不截断、missing usage 冻结、失败不返还、LedgerModel 预留。
- 实跑：`tests/test_d16_acceptance_ledger.py` **7 passed**。

**仍未完成**：真实付费执行器（`scripts/d16_pi_provider_acceptance.py`）没有强制走 Core HTTP；其 paid 分支仍直接 Bot。S246 因此仍未通过。

## S246 HTTP 验收

- `scripts/d16_core_acceptance.py` 真实 CoreService/CoreDirectory/FastAPI/`/v2/messages`/task/reply/receipt；Fake Provider；9/9 场景 PASS，6 项 pytest。
- A 无新 Pi run；B/C 精确工具/106.25/顺序/datetime/证据/无 fallback/receipt。
- **说明**：历史 Kimi A/B/C 执行于改造前，不重复付费；新 paid 分支代码已与 Fake HTTP 共用路径，真实重跑未执行。

## S247 Runbook

[docs/deployment/D16-P-runbook.md](../deployment/D16-P-runbook.md) 已有实际生产 label、D14 根、候选路径、停机/排空/备份/启动/回滚/手机验收和失败停止条件。候选 plist 仍需在 S248 固定工件后生成；本轮未执行生产命令。

## S248 固定候选与回滚复跑

- 固定候选 `~/Library/Application Support/BigFatFishBot-D16/194145b...`：真实目录、无 worktree symlink、只读、443 文件 manifest、Pi SDK 1.8.0、Node v26.12.1、Worker src/main.ts、最小 launchd PATH 下 47/47 smoke。
- **已重新固定**：最终候选 `~/Library/Application Support/BigFatFishBot-D16/c83d9d405e...`，代码 SHA `c83d9d4`；真实目录、非 symlink、只读、MANIFEST；非 editable 安装最终源码。
- 最小 launchd PATH smoke：47/47 PASS（双渠道握手、绝对 Node/Worker、Legacy→Pi→Legacy、SIGTERM 回收）。
- **S238 已绑定最终候选复跑 PASS**：QQ 8055→8070、iLink 2386→2404，234 断言，报告 `D16-S238-migration-rollback-drill-final.json`。
- **S241 已在最终候选 + 项目 venv/显式 Chromium 复跑 2 passed**。

## S249 Kimi D/F 与真实搜索

未获统一费用申请批准；**BLOCKED**。不重复 A/B/C，不使用 NativePromptFixture 冒充 Native，不把模型原生搜索当 Pi 工具。

## S250 全量回归

```text
Python: 529 passed, 4 skipped
S241 项目 venv + 显式 Chromium: 2 passed（标准 venv 中 2 skipped）
S237 HTTP: 6 passed / 9/9 runner
S245 Ledger: 7 passed
S238: 234 断言 / exit 0（194145b 工件）
Worker: 20 passed; Bridge 32; RuntimeControl 20; ProviderTranscript 20; Budget 14
Ruff/format: passed; Worker tsc/Vue typecheck/Vite build: passed
Playwright: 11 passed（上次运行）
```

## 发布门槛

| 门槛 | 状态 |
|---|---|
| S245 全局账本/overrun | 源码与测试完成 |
| S246 真实 HTTP/预算/receipt | paid 代码已走 HTTP；历史真实 A/B/C 未重跑；离线 9/9 + 6 pytest |
| S247 Runbook | 文档完成；生产未执行 |
| S248 固定最终工件 | 通过：c83d9d4 只读候选、47/47 smoke、S238 234 断言、S241 2 passed |
| 全量回归 | 529 passed/4 skipped；S241 2 passed 单独 |
| S249 D/F/搜索 | BLOCKED |

**发布状态：未批准。** 生产未修改，Pi 未启用，未修改人格，未开发 D17/D18。发布前必须完成 S246 paid HTTP、S248 最终固定候选重跑和 S249 授权验收。
