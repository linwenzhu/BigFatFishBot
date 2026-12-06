# D16-P — 最终部署关卡（不再新增 Runtime 开发轮次）
基线 f93a36cd81c0353fd84f9965d6fa0d14bdba78e4，分支 dsh/d16-pi-runtime，执行者 DSH。
固定生产工件 c83d9d405e79e86f92af8a75422281ec0c41eb67 已报告通过 47/47 smoke、234 项回滚断言及真实 Native 2 项。此后 f93a36c 主要修改验收工具；先核对生产业务代码差异，无业务变更则保留已验收工件，不重复全量迁移演练。目标是完成最后几个具体缺陷和可执行部署准备，不再重构 Pi、Provider 或人格系统，不提前开发 D17/D18。
历史费用报告 Mistral 18 次/12265 microUSD、Kimi 10 次/26386 microUSD，共28次/38651 microUSD（估算，非供应商账单）；原总上限1 USD。用户本次要求任务书，不视为新增付费授权或生产部署批准。先执行全部离线任务。

## S251：预算账本最后修复
文件 scripts/d16_acceptance_ledger.py、scripts/d16_pi_provider_acceptance.py、tests/test_d16_acceptance_ledger.py 及必要的预算/搜索验收接线。
1. LedgerModel.complete 当前把缺失 prompt_tokens/completion_tokens 转成0，导致 settle 无法识别 missing usage。检查 Provider 解析层是否也把缺失 usage 默认成0；必须区分可信的真实零值与字段缺失/未知统计。缺失/无效值保留最坏预留、记录 unknown、冻结后续真实请求；不可伪造实际费用。保持现有 overrun 记录真实成本并冻结机制。
2. 当前 historical-kimi 被记入 historical approval，kimi-r1 子授权没有扣除历史10次/26386 microUSD。以本地原始账本与用户授权核对，幂等迁移历史记录，使其既计入全局又计入正确子授权（不得重复计费）；保留历史 Mistral 18次及全部未结算/失败记录。若旧 schema 不兼容，先备份并编写可测试迁移，不删除旧账本或重新种子掩盖历史。核对剩余 Kimi 次数至多10、全局报告剩余金额961349 microUSD，实际保守可用额度可能更少。
3. CLI 不得用本次 --max-paid-micros/--max-requests 自动登记新的授权或改变持久授权范围；独立登记经核实的授权，运行参数仅能收紧本次上限。禁止任意账本位置、跳过历史、新 ID 绕过限制。默认 paid 不得运行全部 A/B/C/D/E/F；只接受明确批准场景，E 一律离线。拒绝 --dry-run 与 --approve-paid 同时出现。关闭账本、临时资源使用 finally。
4. 实际 DeepSeek 搜索独立费用也须受全局及搜索子授权约束。定位真实 deepseek_rest 外部调用边界，调用前事务预留、调用后结算、异常保留；搜索不得借由模型 LedgerModel 间接假定已计费。核对模型/搜索内部重试，每个实际外部 attempt 有独立预留或明确禁用内部重试。不能证明覆盖时禁用真实路径。
5. 新增无网络测试：LedgerModel 缺失 usage 不归零；真实零值正确处理；历史子授权扣减且重复运行不重复；旧账本迁移与未结算保留；未登记授权/CLI扩大限制拒绝；搜索并发预留、失败保留、额度不足无网络请求；重试不会绕过次数。验证跨 approval 总额及冻结仍正确。所有测试必须实际运行并记录结果。

## S252：修复 D/F 实际执行断言
文件 scripts/d16_core_acceptance.py、scripts/d16_pi_provider_acceptance.py、对应测试。
- F 当前在提交消息前读取 engines.selection()['effective'] 作为 final_engine，不能证明实际 Native 执行。改为本轮实际生成证据：引擎调用/结果、真实 PromptManager prepare、最终模型请求来源、fallback状态与 scenario/run/task 关联；配置为 Native 但实际 fallback 必须判 FAIL。不得仅依赖配置选择或全局上次运行状态。
- D 验证真实 Pi web_search（不是模型原生搜索）、来源 URL、工具结果和最终提示词证据，不能以非空回复或任意 URL 代替。D/F 可在同一次合成公开资料任务中联合验收：明确验证全部 D/F 对应断言，不能只执行 D 就把 F 标通过。若需要分开，使用同一批准额度。
- 保留真实与离线统一 CoreService/FastAPI/ASGITransport /v2/messages/task/reply/receipt；每场景独立用户和 run_id，禁止重复规划、旧 run 污染或重复工具。严格 PASS/FAIL/BLOCKED，空矩阵、必测失败、必测阻塞均不能返回成功。输出实际模型与搜索 attempt/费用、Token、时延、脱敏证据；--result-file 正常写报告。
- 使用 Fake Provider 和真实 Native PromptManager 的离线组合测试；新增负控制（配置 Native 但实际 fallback、无有效搜索来源、旧 run、跳过必测场景、E误入付费）并运行既有9项 HTTP 场景。保持生产默认整轮限制用于发布验证；如验收需覆盖高预算，单独标注，不将宽松预算结果宣称为生产默认通过。

## S253：联合真实验收（等待明确批准）
先完成 S251–252，提交费用申请，核实当前生产 Kimi profile/provider/model_id（此前 kimi/kimi-k3.1-pro）及 deepseek_rest 搜索费率、实际账本剩余额度、每次外部调用最坏预留。
建议本轮子上限：Kimi最多10次且不超过核实剩余次数，模型0.30 USD；DeepSeek搜索0.10 USD；合计0.40 USD，包含失败/重试，全部从既有1 USD总额度扣除，不是新增预算。实际可用额度取授权、账本余额与本轮上限最小值。若最坏预留无法覆盖完整场景，停止并提交较小的可行测试方案，不自行放宽限制。
未获明确批准前不得发任何真实模型/搜索请求；标 BLOCKED 并继续 S254–255。
获批后使用隔离状态、合成角色和公开资料，不读取私有生产对话，不修改生产模型选择、不启动真实适配器。实际 Kimi→Pi工具规划→deepseek_rest web_search→来源证据→真实 SillyTavern Native PromptManager→Kimi最终回复→HTTP receipt；记录对应实际 run/task、工具参数/来源/证据、模型和搜索各自账本、实际执行引擎、fallback及结果。证据仅一次、无内部协议泄漏；失败停止，不能自动切换 Provider。不重复已报告通过的 Mistral/Kimi A/B/C；E 只执行离线故障注入。

## S254：生成真实生产配置与可执行 Runbook（部署前硬门槛）
更新 docs/deployment/D16-P-runbook.md；生成本机实际可用候选 plist/services 配置（敏感字段仅本机引用，Git只提交脱敏模板/生成脚本）。不得再次只更新候选路径。
只读核对 D14 实际 app、D11 权威数据库、core/qq/ilink labels、实际 plist、services.json、dual.json、state/roles、outbox/receipt/去重数据、当前模型配置及权限。工件 SHA 与验收工具 SHA 分别记录；若业务代码改变则构建新固定工件并复跑受影响验收。未改变业务代码可沿用 c83d9d4 的回滚证据，校验工件未变。修正 runbook 中 c83d9d4 路径与194145b 文字不一致。Node 使用核实的绝对路径，Worker src/main.ts，最小 launchd PATH。初始 AGENT_RUNTIME=legacy、PI_RUNTIME_ENABLED=true，并验证共享选择文件不覆盖 Legacy。
具体交付命令/脚本：预检及版本/权限校验；停止旧适配器接收，观察队列、inflight、outbox与receipt实际排空，超时停止并恢复旧接收；停止旧Core；一致性备份及 WAL 处理；保留单一权威状态或按已演练的无损迁移方案切换；启动新 Core，/health及版本验证；启动唯一 QQ/iLink 消费者，检查无重复实例。每步写明成功断言、失败分支及回滚命令；禁止未解释的 plist 占位符。备份/状态操作、配置生成与启动检查在隔离候选实际演练，生产命令不执行。
一级回滚管理台 Legacy，后续请求不进 Pi；二级恢复实际旧程序和 plist，保留最新权威数据，不恢复过期备份覆盖新消息。Core正常关闭回收两个 Worker。生产切换获批后先Legacy手机验收，QQ/微信各由用户发送一条合成消息，检查收发/receipt/隔离/去重；另获用户同意才启用 Pi；未经同意不向其他好友发送消息。

## S255：最终签核与发布申请
执行新增专项、全量 pytest、Worker tests、Ruff lint/format、TS/Vue/Vite、Playwright；真实 Native 使用具备 Chromium/Playwright 的项目 venv，区分 skip 与通过。若只改验收工具，勿机械重复已绑定相同业务工件的234项数据库演练；记录工件一致性核查。若改变业务/数据兼容代码则复跑相关演练。
新增 docs/validation/D16-P-deployment-gate.md：逐项 S251–255 实际证据、账本全局/子授权/搜索费用与未结算记录、D/F真实或离线状态、工件SHA与验收工具SHA、具体生产配置/命令、回滚证明、测试实际命令和结果、剩余阻塞。纠正 R3 签核文档中 S246 仍直接 Bot 与已走 HTTP 的矛盾、S238 工件版本矛盾及 S247 完成声明。禁止篡改旧测试日期以冒充本轮复跑。
S251/S252/S254及必要回归通过后提交发布申请；若 S253 未批准/失败，只能提出受限 Legacy 发布申请，不能宣称完整 Pi 验收。未经明确用户批准不得切换或重启生产、启用 Pi、合并主分支、增加付费或开发 D17。提交并推送当前开发分支，报告最终 SHA；不得只提交计划或重复列待办。