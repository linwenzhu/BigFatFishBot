# D16-P-R2 — 发布阻塞清零
基线 194145b30fe3b6f210a786bf8ecc01ae8074d866；分支 dsh/d16-pi-runtime；执行者 DSH。
本轮综合 DSH 自查六项阻塞及 ChatGPT 源码审查。保持既有架构，不开发 D17/D18，不修改人格、生产模型或 Provider 选择。Mistral、Kimi A/B/C 已有报告，不重复付费测试。累计报告28次请求、38651 microUSD（估算），剩余总额至多961349 microUSD；Kimi 子授权报告剩余10次。先核实实际账本与授权；发布任务书不等于新增付费或部署授权。默认离线执行，D/F 真实请求与搜索费用须明确批准后才执行；未获批准继续所有离线工作。

## S237：关闭 S231 验收执行器缺陷（P0）
涉及 scripts/d16_acceptance_ledger.py、scripts/d16_pi_provider_acceptance.py、对应测试。
- 一个固定绝对路径的 D16 全局账本，跨所有 approval_id 累计计算总额，子授权分别限制 Provider/profile/model、次数与金额；导入历史18次/12265及Kimi10次/26386，避免重复导入，保留未知明细为历史汇总。核对原始账本及未结算项，不能仅凭报告假设准确余额。禁止任意 CLI 路径、approval_id、no-seed-history 重置付费额度；测试用临时账本不得连接真实 Provider。授权记录必须预先登记，缺失/不匹配拒绝执行。
- SQLite BEGIN IMMEDIATE 原子检查全局及子授权额度并预留，失败/取消/崩溃保留最坏预留。禁止 min(actual,reserved) 截断实际费用；超预留须记录实际费用、标记 overrun、冻结后续调用并报告。缺失 usage 或不可信费率不得按零结算。检查 Provider 内部重试及搜索独立调用，保证每个实际外部 attempt 被约束；无法覆盖则禁用该路径。
- 改用隔离真实 CoreService、/v2/messages、任务状态、最终回复和 receipt，复用既有 HTTP 测试基础设施；独立端口/状态/合成用户，不启动生产适配器。每场景独立 user/scenario_id，比较执行前后 run_id，只使用本场景记录。普通聊天无新 Pi run；不可把已启动但空闲 Worker 当成本轮执行。明确 PASS/FAIL/BLOCKED/SKIP，必测失败或阻塞退出非零。禁止以非空回复替代断言。
- 检查 calculator 参数与106.25、datetime 参数/真实结果、顺序规划中第二次请求包含前一结果、最终提示词证据、无重复工具、无 fallback、receipt 与 attempt 数量。合成 Fake Provider 覆盖 A/B/C/D/E/F；不重复真实 A/B/C。
- 测试跨 approval/进程累计、并发预留、CLI 绕过拒绝、超额实际结算、缺失 usage/费率、异常重试/崩溃、旧 run 污染、非空错误回复、HTTP 默认预算与预算耗尽（请求/Token/费用分别验证、禁止额外供应商调用、保留最终回复额度）、receipt。必须实际运行并提供断言证据。

## S238：执行 S234 无损迁移与回滚（P0 硬门槛）
上一轮只有 QQ/iLink SQLite backup 与 integrity_check，不算演练。使用现有一致性备份的本机隔离副本，必要时重新只读 backup；保留权限0600，禁止上传原始数据库、密钥或聊天正文。确认旧生产 Core 实际代码与依赖版本，无法确认则阻塞，不以适配器标识替代。
对 QQ 和 iLink 分别使用真实旧程序读取副本，记录 schema/user_version、表与关键业务计数；候选真实程序打开同一受控状态，执行迁移/初始化，经 HTTP 生成合成新消息、outbox/receipt/去重记录（Fake Provider、无真实适配器）；正常关闭后恢复旧程序读取候选期间新增记录，验证原记录和新增记录均可读取、主键关系、receipt状态、重放不会重复消费，integrity_check 正常。检查配置/角色及 SQLite WAL 兼容；如不兼容，设计并实际验证无损逆迁移，无法证明则阻塞。严禁以恢复旧备份覆盖新数据。记录实际命令、退出码、脱敏断言、前后 schema 与计数；不得仅提交方案。全过程不停止、不写入生产。

## S239：固定候选工件与 launchd 环境（P0）
从明确代码 commit 制作独立目录 ~/Library/Application Support/BigFatFishBot-D16/<sha>；app、web 产物不得指向可变 worktree，依赖锁定，记录实际 SHA、文件清单及校验值。若本轮后续代码有变更，重新固定并重新运行受影响验收；报告区分代码工件 SHA 与文档提交 SHA。按真实 package scripts 安装 Python、npm ci、Worker typecheck/test、web build；Worker 使用 src/main.ts，不虚构 dist，SDK 1.8.0。
显式核对 /opt/homebrew/bin/node 实际版本 >=22.19、PI_WORKER_COMMAND 和 PI_WORKER_SCRIPT 绝对路径；使用最小 launchd 等效 PATH 验证真实 Worker 握手，不能只测试交互式终端。默认 AGENT_RUNTIME=legacy、PI_RUNTIME_ENABLED=true，检查共享 runtime 选择文件没有覆盖。隔离端口启动候选 Core，测试管理台/健康/双渠道握手与关闭回收，无生产消费者、无真实消息。记录可重复安装命令与工件验证结果。

## S240：真实搜索（S233/D 场景）
核对当前 deepseek_rest 搜索配置、实际费用及授权，先用离线 fixture 通过完整 HTTP 验证工具调用、来源 URL、证据进入最终人格回复、失败不伪造来源。真实搜索仅在用户明确批准搜索服务及费用、Kimi D 请求额度后执行；使用公开资料合成查询，通过实际搜索 Provider，记录来源、结果、模型和搜索独立费用、receipt、Runtime 与 fallback；不把模型原生搜索冒充 Pi web_search。未授权或不可用标 BLOCKED；若确需受限 Legacy 发布，提出显式禁用相应功能方案供用户批准，不自行降级。

## S241：真实 SillyTavern Native（S233/F 场景）
使用实际运行的 SillyTavern Native PromptManager（此前仅 NativePromptFixture），核对 URL/版本，隔离合成角色与世界书，不修改生产 VERA/TAFFY 或真实会话。优先 Fake Provider 捕获真实组装提示词，无外部付费；证据各一次、角色/世界书/时间上下文存在、无 run_id/私有协议字段、无重复规划、最终回复预算正确。真实 Kimi 最终生成需单独明确授权，在 F 场景与本步骤合并，避免重复费用。Native 不可用需记录具体错误与依赖，不以 Legacy fallback 或 fixture 标通过。

## S242：Kimi D/E/F 验收矩阵
D 与 S240 合并，F 与 S241 合并；E 使用离线故障注入验证工具错误、规划预算耗尽、失败 attempt 不返还、最终回复保留、无重复 Legacy 规划；明确标记 E 为离线通过而非真实付费。提交 A/B/C 历史证据与 D/E/F 新证据，区分真实、离线、阻塞。真实 D/F 先提交最坏费用和请求数计划，核对剩余子授权10次及全局金额，不得自动扩展；未批准时不调用。无需追加 Mistral 或 A/B 基准实验。

## S243：完成可执行部署及回滚 Runbook
更新 docs/deployment/D16-P-runbook.md。使用实际本机路径和实际 label/plist，变量必须有真实赋值或明确安全获取命令，不留未解释占位符；不得暴露密钥。写明停止接收、排空队列和 receipt、停止旧适配器及 Core、最终一致性备份与状态切换、新 Core 健康检查、启动唯一 QQ/iLink 消费者的命令和断言。明确超时与失败停止/回滚条件，避免双开与重复消费。备份/状态迁移脚本须在隔离环境实际演练。一级回滚管理台切 Legacy，后续任务不进入 Pi；允许空闲 Worker 保留，Core 关闭必须回收。二级回滚恢复旧程序/plist但保留最新权威状态，依据 S238 验证。生产命令仅准备，未经用户批准不得执行。
生产切换获批后默认 Legacy，先手机 QQ/微信各一条用户配合的合成消息，核对收发/去重/隔离/登录/receipt；再经用户同意启用 Pi，验证工具及最终人格回复。手机验收不是切换前已经完成的前提；未执行必须标待办。不得擅自向其他好友发送消息。

## S244：回归与发布申请
运行全量 pytest、Worker tests、Ruff lint/format、TS/Vue typecheck、Vite build、Playwright；记录实际命令、结果、skip原因，不删除断言。交付 docs/validation/D16-P-R2-final-validation.md、更新 runbook、账本脱敏汇总与固定候选清单；逐项对应 S237–244，区分通过/失败/阻塞，纠正旧文档前后不一致（如516/521）。不上传数据库、私密聊天或密钥。
发布硬门槛：S237预算与HTTP/receipt正确性、S238双渠道无损迁移回滚、S239固定候选和最小PATH握手、S243可执行runbook、全量回归均通过。真实搜索/Native及D/F未完成时不得宣称完整Pi验收；仅可提出受限Legacy发布申请由用户决定，启用Pi前必须完成相关验收或获得明确功能限制批准。完成所有可执行离线任务，不能只列未完成项即结束；如实际阻塞则提供命令、错误与已尝试方案。提交推送开发分支并给出SHA，等待ChatGPT审查及用户批准生产切换。禁止擅自部署、重启生产、启用Pi或提前开发D17。