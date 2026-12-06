# D16-P-R1 — 生产发布前最后验收

基线：b08fe212c9652392f735515ea7dc23e90baaea99；分支 dsh/d16-pi-runtime；执行者 DSH。
目标：关闭 D16 剩余发布阻塞，不再扩大 Runtime 架构。已报告 Mistral A/B/C 成功，累计真实请求18次、估算12265 microUSD；原批准总额1000000 microUSD，不是新预算。剩余额度至多987735 microUSD，须先核对完整账本、未结算请求及供应商计费差异。用户本次要求发布任务书，不视为批准新增 Provider 付费或生产部署。先完成所有离线工作；Kimi/真实搜索付费须获得明确授权，禁止自动执行。

## S231 修复验收执行器
文件 scripts/d16_pi_provider_acceptance.py；新增对应单元及集成测试。
1. 使用独立持久化验收账本，不能以 Store.open(":memory:") 作为跨进程累计预算依据。导入此前18次、12265 microUSD估算费用及原始可得记录；不得伪造缺失明细。账本包含 approval_id、provider/profile/model、attempt_id、scenario_id、预留/结算金额、输入输出Token、状态及时间；不记录密钥或私有对话。
2. 全批次上限1000000 microUSD，原请求上限20次按既有报告约束处理；若需超过剩余2次，先申请新的请求次数上限（不自动增加费用额度）。账本跨进程锁定或事务原子预留；按最坏输入/输出与可信费率预留每个实际外部 attempt，含重试、失败、最终生成、A/B。未结算保留，不因进程崩溃自动退还。缺失账本、价格、授权范围、额度或模型不匹配时拒绝调用。禁止仅靠场景结束后检查预算。保留默认 dry-run。
3. 每场景独立合成会话及明确 scenario_id；记录执行前后 run_id 集合，只接受本场景新产生的 PiRunResult。普通闲聊不得读取旧 run；区分 configured_runtime 与 executed_runtime。不能用 reply 非空作为成功标准。明确 PASS/FAIL/SKIP/BLOCKED，任何必测失败返回非零。
4. 通过隔离 CoreService 与 /v2/messages、任务结果及 receipt 路径运行；使用实际 Provider、ModelBudget、AgentRuntime、Pi Worker、Executor、SillyTavern 组装。不得为了测试新增独立供应商直连或关闭关键生产逻辑。合成用户、独立端口及状态；不启动生产 QQ/iLink 消费者，不发送真实私人历史。
5. 断言 calculator 参数125*0.85及结果106.25；顺序双工具须证明第二次模型规划读取前一结果、datetime 工具真实执行、结果落入最终提示词/回复，不能以同批工具调用代替顺序规划。断言无 fallback、无重复执行、实际请求次数及 receipt。记录脱敏证据，不输出私有协议或密钥。
6. 无网络测试：重复运行累计、并发预留、超额配置拒绝、失败/崩溃不返还、缺失费率拒绝、旧 run 污染、非空错误回复不通过、预算不足无外部请求。复核真实脚本所有外部请求路径确实受预算控制。

## S232 当前生产 Kimi 模型验证
只读核对实际 active profile、provider、model_id、工具能力、费率、代理；不要假设具体 Kimi 型号。先准备离线协议夹具测试及最小真实验收计划，列每场景最坏费用和请求次数。获得用户对实际模型、剩余费用及请求次数的批准后才可付费；未批准标 BLOCKED，继续其他离线工作。
真实场景：普通闲聊不启动 Pi；单 calculator；顺序 calculator→datetime；使用当前人格引擎的合成角色最终回复；逐项记录模型/工具 attempt、run_id、执行 Runtime、证据、费用及 receipt。若工具协议不兼容，保留错误证据，修复仅限现有适配器的明确兼容问题；禁止自动更换生产模型或修改模型选择文件。Mistral 已有结果保留，不重复付费测试。Legacy/Pi A/B 仅在批准且预算允许时执行，非核心阻塞。

## S233 搜索与 SillyTavern 验收
核对实际搜索 Provider、启用状态、价格及授权。先离线测试搜索工具来源与证据传递，再在获准的搜索服务及费用范围内做公开资料查询；验证实际工具执行、来源 URL、证据引用、无虚构来源、无跨用户数据。不得使用无授权付费搜索。
SillyTavern Native 必须尽量走真实 PromptManager，而非仅 NativePromptFixture；使用合成角色及世界书，断言证据恰一次、角色与时间上下文保留、无 run_id/供应商私有字段、模型预算正常、无重复规划。若本机 Native 无法运行则报告具体阻塞，不把 fallback 或 fixture 当成 Native 实测。工具异常/预算耗尽优先使用离线 fake，不浪费真实费用。若搜索不可用，可提出保持搜索禁用的受限发布方案，由用户决定。

## S234 数据迁移与无损回滚演练（发布硬关卡）
只读盘点实际生产 Core/QQ/iLink label、plist、启动参数、state、SQLite schema/WAL、outbox/receipt/去重记录、角色和模型选择。确认实际 Core 版本，不能用适配器标识替代。禁止停机或修改生产。
使用 SQLite backup API 或一致性快照制作本机受控副本；保持权限，不上传 DB、聊天记录、密钥。若不能取得安全一致快照，先用合成数据库演练并标记真实兼容性未验证。候选和旧程序分别在隔离端口、无生产消费者的环境运行；验证旧数据读取→候选迁移→生成新聊天/receipt/去重记录→旧程序回滚读取新记录。核对行数、主键、消息和 receipt 关系、重复消费、角色/配置兼容性；备份恢复不能覆盖新消息。若旧程序不能读取新 schema，设计经过测试的无损回滚迁移，禁止直接恢复旧数据库作为解决方案。记录命令、退出码、脱敏断言及失败处理。

## S235 可执行生产 Runbook
新增 docs/deployment/D16-P-runbook.md。以真实本机路径、label、命令为准，不留未解释占位符。候选必须固定提交快照/独立安装，不使用可变 worktree symlink 作为最终生产工件；记录 commit、依赖锁、Node绝对路径、Worker入口、Web build及校验结果。候选默认 AGENT_RUNTIME=legacy、PI_RUNTIME_ENABLED=true；确认共享选择文件不会覆盖默认设置。使用现有 Node 与 SDK 锁定版本，按实际 package scripts 构建/测试，不虚构 dist。
编写停接收/排空任务、停止旧适配器和 Core、最终一致备份、状态切换、启动新 Core、health、启动唯一适配器实例的逐条命令，明确每步成功断言、失败停止条件。避免双重消费者。一级回滚切 Legacy 并验证后续任务不进入 Pi；空闲 Worker 可保留，Core 关闭必须回收全部进程/RPC。二级回滚恢复旧程序及 plist、保留最新权威状态，验证无丢失/重复。所有真实生产命令仅编写，不执行。
手机验收须在生产切换获批后完成，不能把手机验收作为执行生产切换前必须已经完成的矛盾关卡。明确微信、QQ 各自的合成测试消息、送达/去重/隔离检查及用户配合事项。未经用户同意不向其他好友发送消息。

## S236 发布申请与全量回归
运行 pytest、Worker tests、Ruff lint/format、TS/Vue typecheck、Vite build、Playwright；新增测试不能删除既有断言或用 skip 掩盖缺陷。记录实际命令、结果、skip原因。新增 docs/validation/D16-P-R1-final-validation.md，按 S231–236 编号逐项标明完成/失败/阻塞；纠正旧报告中“未执行”与后文已执行相互矛盾、编号与任务书不符的问题。保留全部18次历史费用及本轮实际新增账本，区分估算和供应商账单。记录真实模型场景证据及未执行项、候选 SHA、回滚演练结果、实际生产未修改证明。
发布门槛：验收脚本预算与正确性通过；当前生产模型工具能力得到真实验证（或用户明确批准受限 Legacy 发布）；迁移/回滚演练通过；候选固定且 runbook 可执行；全量回归无新增失败。搜索或 Native 未验收时明确功能限制，不自行宣称完整 Pi 验收。提交并推送开发分支，报告 SHA 和发布申请；等待 ChatGPT 审查及用户生产部署批准，不合并主分支、不重启生产、不自动启用 Pi。禁止开发 D17/D18、改变人格、重构 Provider/Runtime 或增加无关依赖。