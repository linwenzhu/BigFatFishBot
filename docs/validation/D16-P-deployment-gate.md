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

- 搜索费用已接入：`LedgerSearchProvider` 包裹真实 `deepseek_rest` search/fetch 边界，调用前事务预留 750 micro、调用后按固定价结算、异常保留全额；独立 `search-r1` 子授权 0.10 USD/8 次；搜索计入全局金额但不占模型请求次数。内部重试每次经过包裹，无法绕过。
- 新增 3 项搜索测试：预留先于网络、失败保留、额度不足不发请求、冻结后拒绝、并发不超卖。
- 实跑：`tests/test_d16_acceptance_ledger.py` **13 passed**。

## S252 D/F 断言

- `CoreHttpAcceptance` 新增 D/F live 场景；D 检查 Pi `web_search` 工具、source URL、EvidenceContext、最终提示/回执；F 检查实际引擎版本记录、Native 提示、工具证据、无 fallback。
- `final_engine` 现在取本轮 `EngineManager.versions` 的实际引擎，不再只读提交前的 `selection()`；配置引擎另存 `configured_engine`。
- paid A/B/C/D/F 共用 Core HTTP；`kind` 场景和 Fake Provider 仍保留 9/9、6 pytest。
- 修正 D 断言：外部检索回复按隐私设计只写临时事件不写 `turns`；来源 URL 从持久化来源集、工具结果和最终提示词中提取；预算停止（`tool/model call limit exceeded`）与协议失败区分。
- 新增 DF 联合场景（真实 Pi web_search → 证据 → 真实 SillyTavern Native → HTTP receipt），以及负控制：跳过必测场景返回非零、paid 拒绝 E、`--dry-run` 与 `--approve-paid` 互斥、paid 必须显式指定场景。
- **真实 DF 运行两次（均在已批准额度内）**：
  - 运行 1：Pi 实际执行 `web_search`×2 + `read_url`×3，真实 `api-docs.deepseek.com` 来源进入最终提示，6 条证据各一次，无协议泄漏，实际引擎 `sillytavern`，回执幂等；仅因当时「预算停止」判定缺陷被判 FAIL（Pi 用满有效工具上限 5）。
  - 运行 2：判定已修正，预算停止正确识别（`tool call limit exceeded (max_tool_calls=4)`），证据/引擎/回执全部通过；但 Kimi 在 Pi 内只发了 `read_url`/`calculator`，未再发 `web_search`（预检索已由 Pi 规划前的真实 REST 检索完成），`pi_web_search_tool` 未过。
- **结论：DF 没有单次全绿的正式 PASS**，证据分散在两次运行；不放宽断言。Kimi 子授权仅剩 1 次请求，无法再跑完整场景。

## S253 联合真实验收

已按既有批准额度执行真实 DF（Kimi 6 次、搜索 3,000 micro，均在上限内）。剩余：全局 855,434 micro / 3 次模型请求；Kimi 子授权 1 次；搜索子授权 4 次/97,000 micro。
**申请**：为取得一次单次全绿的 DF 正式报告，需追加 Kimi 4 次请求（最坏约 0.03 USD，仍在 1 USD 总额内）。未批准前不再发起真实请求。

## S254 可执行生产配置与 Runbook

- 新增 `scripts/d16_deployment_preflight.py`；实际读取 D14/D11、候选、Node/SDK、DB integrity，生成 `$CAND/launchd/com.bigfatfishbot.d16.{core,qq,ilink}.plist` 与候选 `state/services.json`/`dual.json`。
- 实跑输出：**PREFLIGHT PASS**；候选 `c83d9d4` 只读、非 symlink、Node v26.12.1、Pi SDK 1.8.0、DB v11 integrity ok、默认 Legacy、共享选择文件不覆盖。
- [Runbook](../deployment/D16-P-runbook.md) 已改实际 label、候选 plist、排空/备份/启动/回滚命令，无未解释候选占位符；生产未执行。
- 候选 `app/scripts/d16_deployment_preflight.py` 已复制并实跑通过。

## S255 最终签核

```text
Python: 537 passed, 4 skipped
S241 项目 venv + 显式 Chromium: 2 passed（标准 venv 2 skipped，不冒充通过）
S237/HTTP: 9/9、8 pytest（含跳过必测/拒绝 E 负控制）
S238 最终候选: QQ 8055→8070、iLink 2386→2404、234 断言、exit 0
S239/S248: 47/47 smoke，最小 launchd PATH
Ledger: 13 passed
Worker: 20 passed；Bridge 32；RuntimeControl 20；ProviderTranscript 20；Budget 14
Playwright: 11 passed
Ruff/format、Worker tsc、Vue typecheck、Vite build: passed
```

## 账本（实读固定账本）

- 全局：**37 次 / 144,566 microUSD**，剩余 **855,434 microUSD / 3 次模型请求**，未冻结
- Kimi 子授权 `kimi-r1`：已用 19 次/129,301 micro（含历史 10 次），剩余 **1 次**
- 搜索子授权 `search-r1`：已用 4 次/3,000 micro，剩余 4 次/97,000 micro
- Mistral 历史 18 次/12,265 保留；所有估算非供应商账单

## 发布申请

- **完整 Pi 发布：不批准**。真实 DF 两次运行各差一项，无单次全绿 PASS；需追加 4 次 Kimi 请求完成正式验收。
- **受限 Legacy 发布**：可申请。生产业务保持 Legacy，Pi 不启用；S254 候选/Runbook/回滚证据已就绪，但仍需用户明确批准部署和手机验收。
- 生产未执行任何写操作、未重启、未修改人格、未开发 D17/D18。
