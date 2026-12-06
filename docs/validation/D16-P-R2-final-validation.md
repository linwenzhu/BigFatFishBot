# D16-P-R2 发布阻塞清零验收

基线：`194145b30fe3b6f210a786bf8ecc01ae8074d866`；生产未部署、未重启、Pi 未启用。

## S237 验收执行器

- 新增 `scripts/d16_core_acceptance.py`：真实 CoreService/CoreDirectory/FastAPI/httpx ASGITransport `/v2/messages`/task/reply/receipt；Fake Provider、两个独立渠道 store、无适配器、无网络、无付费。
- 6 项 HTTP pytest 通过；独立 runner 实际运行 **9/9 场景 PASS、exit 0**：A/DUAL 1 supplier call、0 Pi run；B 3 calls/calculator；C 4 calls/calculator→datetime、第二次规划读取 106.25；REQUEST 保留最终请求；TOKEN/COST 规划关闭但最终请求保留；ERROR 负控制 `would_pass=False`；DUPLICATE 3 次工具执行负控制。普通 A 无新 Pi run，B/C 新 run、无 fallback、receipt/去重。
- 持久账本 `scripts/d16_acceptance_ledger.py`：跨 approval 全局累计、原子预留、失败不返还、并发不超卖、overrun 冻结；5 项单元测试。
- **仍部分**：实际 Kimi A/B/C 历史执行走旧直接 Bot 路径；`--core-http` 是离线 Fake Provider 路径，不能与 `--approve-paid` 同用。HTTP 执行器本身已实际 9/9 通过，但真实支付路径尚未改走它。

## S238 无损迁移/回滚

已实际执行 [演练脚本](scripts/s238_migration_rollback_drill.py)：

```text
S238 PASS: QQ 8055 → 8070 行；iLink 2386 → 2404 行
234 项断言通过，exit 0
```

- 生产旧 Core D14、Python 3.12.14；SQLite backup API 副本权限 0600、integrity ok、v11。
- 旧程序读取副本 → 候选打开（schema 不变）→ 隔离候选 HTTP 生成合成 inbound/outbound/receipt/dedup/turn → 旧程序读取候选新记录。
- 旧行保留、新增行可读、同 message_id 重放 202 同 task、不重复消费；integrity ok、外键 0；无反向迁移。
- 未启动生产适配器/未写生产、未上传 DB；使用 DemoModel，无真实 Provider/手机。
- 证据：[JSON](D16-S238-migration-rollback-drill.json)、[说明](D16-S238-migration-rollback-drill.md)。

## S239 固定候选

- 候选：`~/Library/Application Support/BigFatFishBot-D16/194145b30fe3b6f210a786bf8ecc01ae8074d866`。
- 真实目录（非 worktree symlink）、`git archive` 源码、真实 `web/dist`；443 code files/29,949 full files manifest；只读 chmod。
- Python 依赖非 editable 安装；Pi SDK 1.8.0；Node `/opt/homebrew/bin/node` v26.12.1；Worker `src/main.ts`；无 dist 虚构。
- 最小 launchd PATH（`/usr/bin:/bin:/usr/sbin:/sbin`）下：绝对 Node 可握手，相对 `node` 不可用；Legacy→Pi→Legacy、47/47 smoke、双渠道 PIDs 不同、SIGTERM 回收无残留。
- 限制：候选绑定代码 `194145b`；后续 S241/S237 代码变更需要重新固定；`test_d11_round_three` 在只读 app 直接运行会写默认 data，需外部 DATA_DIR。

## S240 真实搜索

**BLOCKED**：当前 `deepseek_rest` 搜索费用未获明确授权；未调用真实搜索。离线 HTTP/工具路径由 S237 Fake Provider 覆盖，但不能冒充真实搜索。

## S241 真实 SillyTavern Native

- 实际 ST 1.19.1（revision `82b64a4`）、PromptManager.js hash 匹配、Chrome for Testing；真实 `SillyTavernRuntime`/`SillyTavernEngine`，非 NativePromptFixture。
- 2 测试通过（项目 `.venv` + `SILLYTAVERN_CHROMIUM`）：真实 prepare 1 次，证据各一次，角色/世界/时间保留，无 run_id/私有协议，预算正常，无重复规划。
- 在标准测试 venv 中因 Python Playwright/浏览器缓存缺失会 skip；必须用项目 venv 和显式 Chromium 运行。

## S242 Kimi D/E/F

- A/B/C 已真实通过（历史报告：A1、B3、C3；Kimi 账本 10 请求/26,386 micro）。
- D 搜索、F 真实 Native 最终生成需统一搜索/费用批准；**BLOCKED**。
- E 工具错误/预算耗尽由离线 Fake Provider 预算测试覆盖，标记离线通过，非真实付费。

## S243 Runbook

已更新 [D16-P Runbook](../deployment/D16-P-runbook.md)：实际 label、候选路径、最小 PATH、停止/排空/备份/启动/回滚、手机验收、失败停止条件。生产命令未执行。

## S244 回归

```text
标准 Python: 529 passed, 4 skipped
S241 项目 venv + 显式 Chromium: 2 passed
S237 HTTP: 6 passed
Ledger: 5 passed
Worker: 20 passed
Pi Bridge: 32; RuntimeControl 20; ProviderTranscript 20; Budget 14
Ruff/format: passed
Worker tsc/Vue typecheck/Vite build: passed
Playwright: 11 passed (last run)
```

200 项 S238 断言另见演练报告；4 skipped 中 2 项为 S241 在无 Chromium/Playwright 的标准 venv 下跳过，不是通过。

## 发布门槛

| 门槛 | 状态 |
|---|---|
| S237 预算 + HTTP/receipt | 部分：HTTP/ledger 测试通过；真实支付路径仍未强制 Core HTTP |
| S238 双渠道迁移回滚 | 通过（隔离副本，DemoModel） |
| S239 固定候选 + 最小 PATH | 通过但候选代码 SHA 194145b 早于本轮 S237/S241 变更，需重新固定 |
| S243 Runbook | 通过文档，未执行生产 |
| 全量回归 | 529 passed/4 skipped；S241 单独 2 passed |
| S240/S242 D/F 真实搜索/Native | BLOCKED，未获搜索费用批准 |

**发布状态：未批准。** 生产未修改，Pi 未启用，未修改人格，未开发 D17。
