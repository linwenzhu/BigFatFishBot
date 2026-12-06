# D16-P 最终部署关卡验收

基线：`f93a36cd81c0353fd84f9965d6fa0d14bdba78e4`；生产工件 `c83d9d4`；生产未部署、未重启、Pi 未启用。

## S251 预算账本

**已修复源码和测试**：

- `LedgerModel` 不再把缺失 `prompt_tokens/completion_tokens` 当 0：缺失/非整数/<=0 prompt 或无效 completion → 保留最坏预留、记录 `unknown`、冻结后续付费；真实零 completion 可结算，真实零 prompt 视为不可信。
- 历史 Kimi 10 次/26,386 micro 已从 `historical` 迁移到 `kimi-r1` 子授权，资产只计一次；全局仍为 28 次/38,651。
- 固定全局账本，跨 approval 累计；`BEGIN IMMEDIATE`；失败/取消/崩溃保留；实际超预留记录 overrun + 全局冻结，不截断；未登记/scope 不匹配拒绝。
- 临时 CLI 不能改变持久授权；`--ledger-file`/`--no-seed-history` paid 模式拒绝；`--dry-run` 与 `--approve-paid` 互斥。
- 新增 10 项无网络测试：历史迁移幂等、Kimi 子授权扣减、缺失 usage、真实零、超预留冻结、并发、跨 approval、失败/取消、scope 拒绝、LedgerModel 预留。
- 实跑：`tests/test_d16_acceptance_ledger.py` **10 passed**。

**未完成**：真实 `deepseek_rest` 搜索独立外部调用的全局/搜索子授权预留尚未接入生产 Network 边界；真实搜索只能标记未验，不能宣称 S251 全部完成。

## S252 D/F 断言

- `CoreHttpAcceptance` 新增 D/F live 场景；D 检查 Pi `web_search` 工具、source URL、EvidenceContext、最终提示/回执；F 检查实际引擎版本记录、Native 提示、工具证据、无 fallback。
- `final_engine` 现在取本轮 `EngineManager.versions` 的实际引擎，不再只读提交前的 `selection()`；配置引擎另存 `configured_engine`。
- paid A/B/C/D/F 共用 Core HTTP；`kind` 场景和 Fake Provider 仍保留 9/9、6 pytest。
- **D 真实执行失败**：HTTP 任务 completed/failed 不满足 Pi 规划；实际 `executed_runtime=legacy`，无新 Pi run，无 Pi web_search；F 未执行。不能标记 D/F 通过。

## S253 联合真实验收

**BLOCKED**。未获本轮明确费用批准；本轮未发真实模型/搜索请求。已提交计划：Kimi 至多 10 次/0.30 USD，DeepSeek 搜索 0.10 USD，合计 0.40 USD，从既有 1 USD 总额扣除；等待批准。

## S254 可执行生产配置与 Runbook

- 新增 `scripts/d16_deployment_preflight.py`；实际读取 D14/D11、候选、Node/SDK、DB integrity，生成 `$CAND/launchd/com.bigfatfishbot.d16.{core,qq,ilink}.plist` 与候选 `state/services.json`/`dual.json`。
- 实跑输出：**PREFLIGHT PASS**；候选 `c83d9d4` 只读、非 symlink、Node v26.12.1、Pi SDK 1.8.0、DB v11 integrity ok、默认 Legacy、共享选择文件不覆盖。
- [Runbook](../deployment/D16-P-runbook.md) 已改实际 label、候选 plist、排空/备份/启动/回滚命令，无未解释候选占位符；生产未执行。
- 候选 `app/scripts/d16_deployment_preflight.py` 已复制并实跑通过。

## S255 最终签核

```text
Python: 532 passed, 4 skipped
S241 项目 venv + 显式 Chromium: 2 passed（标准 venv 2 skipped，不冒充通过）
S237/HTTP: 9/9、6 pytest
S238 最终候选: QQ 8055→8070、iLink 2386→2404、234 断言、exit 0
S239/S248: 47/47 smoke，最小 launchd PATH
Ledger: 10 passed
Worker: 20 passed；Bridge 32；RuntimeControl 20；ProviderTranscript 20；Budget 14
Playwright: 11 passed
Ruff/format、Worker tsc、Vue typecheck、Vite build: passed
```

## 账本

- 全局：30 次 / 66,498 microUSD（含 2 次失败的 D 尝试 27,847）
- 全局剩余：933,502 microUSD / 10 次
- Kimi 子授权：12 次/54,233，剩余 8 次/933,502（历史 10 次已正确扣入）
- 未冻结；历史 28 次/38,651 与后续 D 失败分开记录。
- 真实搜索尚无独立搜索账本记录。

## 发布申请

- **完整 Pi 发布：不批准**。S253 D/F 未批准/未通过，S251 搜索费用未接入，S241 标准环境 skip。
- **受限 Legacy 发布**：可申请。生产业务保持 Legacy，Pi 不启用；S254 候选/Runbook/回滚证据已就绪，但仍需用户明确批准部署和手机验收。
- 生产未执行任何写操作、未重启、未修改人格、未开发 D17/D18。
