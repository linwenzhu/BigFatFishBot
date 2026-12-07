# D17 — BigFatFishBot 工程可靠性整顿总任务书

负责人：ChatGPT（架构、审查）；Codex（核心实现）；DSH（管理台、验收、发布准备）。用户要求全面整顿当前代码，特别是近期 DSH 改动，不再以临时补丁代替正确的业务设计。本任务不是新功能开发，也不是推倒重写。

## 0. 基线、冻结范围和执行纪律

- 生产集成开发基线：`c9511feb8157a0568dacadee6c3bd5e5c2c5f194`（dsh/vera-daily-writing-integration）；实际生产 release 据最新报告为 `547e440aabe4de85bc1ba1e31ca4ff8e2fac5956`，执行前在本机核验，不得把文档提交误当运行版本。
- D16 基线：`1e1104d2337bbc4d3c2d8af2e9df6962dfb8329b`；main：`39f388bb3c297e35e3b15c5b0f5eee61f6b23055`；W5 独立实验：`38d9a881f6957afe9113b01d22ff5833487d46d5`。先核实最新 SHA/祖先关系及未合并修复，记录变化，禁止覆盖其他 Agent 的工作。
- Codex 从含本任务书的集成分支 HEAD 建 `codex/d17-reliability`；按 S01、S02、S03、S04、S05、S07 顺序独立提交，每个 commit 包含代码、对应测试和验证结果。不要将 W5 实验合入；保留实验分支。
- DSH 可先在独立 `dsh/d17-preflight` 只读核对现场与编写合成 E2E 计划，不修改共享核心模块；Codex 核心提交经 ChatGPT 审查后，从确认过的 Codex SHA 创建 `dsh/d17-release` 执行 S06、S08、S09。禁止两边同时改同一文件、跨分支 cherry-pick 未审核补丁或直接推送 main。若用户另有指令更新分工，以最新明确指令为准。
- 现有聊天 DeepSeek + Pi、VERA v13、QQ/iLink 绑定、SillyTavern Native、用户与角色隔离、当前写作 Kimi 官方中国区配置、当前批准的预算（报告单篇/单用户/全局5 CNY、每日3请求）、授权状态、每日自动任务关闭、现存素材/作品全部保留。先实际核验配置，有差异仅记录，不擅自改回旧值。
- 本轮离线及隔离测试优先；真实付费模型请求、向外部发送真实聊天素材、文章发送、自动任务激活均为0。不得使用生产真实聊天作测试 fixture；禁止提交聊天正文、私有身份、凭证、库、备份。不得调整为更宽松的网络/授权/预算来“通过测试”。嘉然人格、W5 新写作 Skill 和 AIHubMix/Mistral 实验保持隔离；不以本任务授权任何新外部处理方。
- 本任务授权开发、隔离验收和发布候选准备；真实生产切换、main 更新及生产数据迁移执行须经最终审核和用户确认。发现线上严重风险报告具体紧急缓解建议，不自行停服务、删数据或变更授权。所有阻塞如实记录，不伪造测试通过。

## S01 [Codex/P0] 统一实际请求计量、重试与日志

证据：`providers/compatible.py:105–164` 在内部重试 POST（5xx、timeout、HTTPError、ValueError）；`budget.py:228–377` 按一次调用预留；`daily_writing/runtime.py:618–621` 直接 print repr(error)；compatible 日志取上游 message。先确认各 adapter（兼容、官方、SDK transport、代理）及普通聊天、Pi、写作、探测/验收的真实重试路径，不能只修一个 provider。

实现：
1. 定义统一单次物理请求契约：付费 POST 默认无隐式重试、无重定向；SDK/HTTP transport 重试关闭或明确纳入上层 attempt 预算。区分 pre-egress 确定未发送、已出站、响应未知、确认失败、已结算；任何可能已执行的请求不自动重复发送。只读模型目录 GET 可以保留有限安全重试。若未来允许显式重试，必须每次独立预留、授权、计量和限制，且不能以客户端超时推断未计费。
2. `ModelBudget`/全局共享预算/TurnExecutionBudget 对每次物理请求保守预留，记录稳定 attempt ID 与 provider/model/用途/币种；成功按可信 usage 结算，未知保留；缺失、负数、重复、超预留 usage 明确冻结/告警，不能静默超额或重复结算。区分预留、已知实际和未知，不伪造 usage；兼容现有全局请求数、用户限额及写作双币种账本。检查多渠道共用进程锁的适用范围，不能假定多进程安全；若单 Core 是部署契约，明确并验证单写者，不盲目引入分布式设施。
3. 统一固定错误码和结构化日志字段白名单（attempt id、模型、provider、HTTP 状态、耗时、错误类别）；删除异常 repr、上游 message/任意 error code 或 payload 的直出；日志字段、stderr/管理台错误、导出和报告都用脱敏策略。保留可诊断性，不记录 API Key、请求/回复正文、用户身份或内部路径中的隐私。解析非 dict 的 error 等异常形状时不抛二次错误。
4. 合成 HTTP 服务测试：500、429、ConnectTimeout、ReadTimeout、200 非法 JSON、连接中断、真实发送后超时、SDK/transport 自动重试关闭、无网络预检、取消、重复结算、缺失 usage、超预算、双渠道并发。断言每次物理 POST 的独立记账和请求数，敏感 sentinel 永不出现在日志/错误/导出。Kimi 写作单 egress 与官方 Mistral endpoint 原产地限制不得回归。

## S02 [Codex/P0] 历史素材来源与授权事务一致性

证据：`scripts/w4_history_import.py:93–348,359–439` 仍以 turns 为主循环；仅独立统计 surviving inbound/outbound，未真正穷举独立正文；分片存在即可抑制完整回复，apply 未重新核对所有来源/质量授权/留存/绑定。报告固定 Asia/Shanghai（446–470）；质量语料正文与实际投递证据不可混为一谈。旧数据正文已删除时不得恢复或伪造。
1. 建立单一 canonical material/source repository（名称可调整但职责固定）：独立遍历合法 inbound、accepted outbound、turn/event、已单独授权用于创作的 quality_turns、已存 dw_material；利用真实 event/origin/task/batch/part 关系映射，确认 scope/channel/account/peer/persona/generation/consent/source availability、时间精度与投递证据。优先独立真实消息，整轮作为有据 fallback，不能将未发送草稿或摘要当原文。质量语料明确标记 round-level/quality 来源，不声称逐条收发或已读。已接受部分分片不等于整轮完整；仅证明全覆盖才删除旧副本；不能可靠对应则标 uncertain/partial，不按正文全局去重。覆盖不足不可声称100%。
2. 设计 additive migration/provenance 字段：稳定来源键、source_kind、原始 persona version、可信日期/时间精度、原始消息/轮次粒度、投递置信度及历史许可关联；保留旧 hist/u/v/qt 来源，逐条迁移；旧记录证据不足标 legacy_unknown，不编造。原版本记录不改写为当前版。支持历史素材与当前 VERA 创作版本分开，按原时间及实际订阅 IANA timezone 显示。历史默认 partial。
3. 历史导入走受控本地维护服务/Store 事务；dry-run 默认真正只读，apply 事务中重新读并核对真实 source、当前用户状态、VERA grant、model consent、profile fingerprint、generation、consent revision、channel/account/peer、历史范围、质量语料授权与当前全局/用户 retention。历史许可只覆盖明确范围，不将不连续区间合并成无证据连续区间；不回填 consent 时间、不生成确认码、不绕过撤权/forget/reset；权限变化或来源删除停止该 scope，计划中旧正文不可复活。禁止私自延长留存；质量语料30天策略不等于写作授权30天。仅保留合规现存原文。
4. 复用现有 DB schema/Store 和事务边界，不引入第二套权威库。导入支持确定性的 source 对账，输出计划数量与实际插入/更新/删除的 rowcount，区分已存在、确实遗漏、过期、缺原文、证据不足、权限不符。按 scope/date/version/粒度聚合，不输出原始标识/正文。私有报告原子安全写入（0600，拒绝 symlink）；不要在在线库直接绕过业务事务。现场审计仅只读，本轮不重新导入生产。
5. 测试独立 inbound/outbound 不依赖 turns、batch、多分片部分接受、整轮与质量副本、同文不同消息、跨日、旧版本、当前模型切换、未知时间、source 被删、质量权限撤回、授权/代数/留存竞争、幂等、多账号隔离、重复运行零新增、历史区间缺口及迁移回滚。确认后续实时采集与归档前保存不受影响。

## S03 [Codex/P1] 每日创作任务/尝试状态机

证据：`planning.queue_manual` 唯一 scope/date 任务及 existing.reason 阻止再次生成；`runtime.reserve:623–731` 先 mark_once/claim 再申请系统预算；W4-R2 多次手工删除未调用模型的 skipped jobs。
1. 将“一天一个作品”与“一次付费生成 attempt”分离。保留任务/文章/投递记录与审计，按合法 scope/day/time window 做稳定唯一键。预检失败不创建占用资格的任务；无实际 egress 的可恢复失败（上下文/预算/配置/授权变更等）按当前权限和新快照允许重新预检及提交，绝不要求直接删库。已出站未知不自动重试；已生成默认复用，已送出不重复发送；保留现有一次创作和防重契约，不引入任意重生成接口。
2. 统一状态转换表及 CAS：preflight、pending、reserved、egress_started、generated、retriable_pre_egress、unknown、terminal、delivery 等（可适配现有 schema，不强制改全部状态名）。每个转换有触发、幂等键、允许前置状态、事务边界及失败恢复策略。仅确定未出站时释放预算/日资格；不得事后猜测。双数据库预留不能假装跨库原子事务，使用持久 reservation/attempt 和补偿/恢复，崩溃在每个边界可判定或保守冻结。保留账本，不清理已计费/unknown 证据。
3. 修改日期 API、预检及管理端契约：明确可重试未出站、需重新授权、预算不足、素材不足、已有作品、发送未知等；响应给稳定 reason_code 和允许操作，不让旧 reason 永久禁用按钮。保留真实历史作品、手动投递和自动关闭配置。
4. 测试：全局预算拒绝不烧掉日资格；上下文过大后修改配置可重新申请；同日并发只能一个真实 egress；取消/断电在每个 reservation/claim/egress/settle 边界；请求超时无重复；已有文章/已发送/部分发送/unknown 不重生成或盲目重发；新材料 cutoff 不破坏已冻结任务；迁移前后已有 skipped jobs 可在有证据无 egress 的情况下走恢复流程。

## S04 [Codex/P1] 统一素材查询、快照和准确预检

证据：planning.py:42–50、112、140–146 与 material.py:46–79 重复查询及排序不同；预估固定 96000 输入，实际使用 prepared.input_bound；历史人物版本元数据未传入实际消息包。
1. 使用 S02 repository + 单一 WritingPlanBuilder，日期列表、preview、queue、prepare_day、生成前校验共用同一过滤、稳定排序（时间+可靠顺序+source ID）、角色和授权规则。快照绑定 scope、generation、consent、profile 指纹、日期/时区/cutoff、素材来源与内容哈希、版本、实际准备的写作 prompt/skill hash、配置；无关未来新增素材不改变冻结 cutoff；撤权/删除/关键内容变更时 fail closed。生成前重建并核对快照，不把原始内容泄露到 UI。
2. 区分 writing_persona_version 与 source_persona_version；合法的同一 VERA 旧版本可用于当前人物书创作，保留来源版本/时间精度；不以版本号单独证明身份，未知/伪造或其他 persona 拒绝。当前人物书的静态可知设定可用，但不能将后来发生的剧情/用户记忆倒填到历史日期；检查实际时间证据和 vault redaction，旧作不是事实。写作素材不反向污染正式记忆。
3. 真实 preview 离线构建相同 Prompt，按实际 prepared.input_bound + output/reasoning reserve、验证后的 provider rate/FX 算每篇保守报价，并检查单篇/用户/全局剩余额度和请求数；明确只是估计不是保证，不创建付费请求/任务。移除固定96000报价，不自动提高128K/5元；实际输入按模型上下文能力和预算上限取较小值。适当减少重复 JSON 开销；默认确定性、本地、有据的上下文选择（主题/有效消息优先、保留用户声音及必要时间顺序，显示选用/省略数及原因），素材库保留完整，不靠第二个付费摘要调用，不静默截断；不足明确提示。避免用通用口头禅/长度单指标判断文学价值。W5 写作提示词独立，不在 D17 合入。
4. 测试：2条 vs 324条报价不同、不同长度/费率/币种/FX、超预算、同时间素材稳定排序、正文更新/撤权/删除、旧版本 metadata、历史角色知识边界、preview/实际 prepared ID 与 token bound 一致、选用/总数准确、128K 上限与真实上下文限制。用合成数据复现此前 324条的场景，不使用私聊正文。

## S05 [Codex/P1] iLink 投递状态及双渠道可靠性

证据：ilink_context.py:78–86 将冷却不足10秒视为 waiting_context；delivery.py:215–219 对同 witness 的 waiting_context/waiting_limit 跳过；存在等待新消息的无谓阻塞。
1. 区分 temporary cooldown（waiting_cooldown，retry_at）与 token/witness 缺失或过期、平台限制（等待真实新入站）、真正拒绝、accepted、unknown。冷却无出站不消耗真实发送 attempt，不要求刷新 witness；按剩余间隔恢复并保留顺序；真正过期不得复用旧 token，不自动伪造心跳或规避平台限制。普通聊天与主动投递共享必要节流且普通聊天优先；多分片不抢占或阻塞正常对话，进程重启丢弃缓存仍安全。不同账号/peer/witness 隔离。
2. 统一 outbox 授权、lease、receipt CAS、稳定 part ID/hash；发送前复核真实用户/当前 grant/consent、绑定、代数、手动/自动许可、投递总开关及有效期，正确区分历史已生成文章的模型来源与当前写作 profile（不得因同名 profile 偷换授权，也不无谓阻止仍合法的已有文章）；明确文章是否能再次投递。接口 accepted 不等于用户已读，unknown 不盲目重发。检查 QQ 回执及 duplicate lease，不能只修 iLink。
3. 合成时钟、SDK、HTTP 两渠道测试：正常聊天后1秒触发→冷却→相同 witness 10秒后允许；真正 expired/-14 要新合法入站；多分片顺序、重启、租约过期、重复/迟到回执、取消、撤权、自动关闭、手动开关、未知结果、平台拒绝、账号隔离。不得进行真实微信/QQ 推送测试。

## S07 [Codex/P1] Provider 生命周期、Pi 边界与管理认证

证据：compatible.py:73–83 在 proxy 时自行创建 AsyncClient；agent/bridge.py 等大量桥接代码，需以职责与实测判断，不以行数本身判缺陷。admin.py install_admin 启动时固定 credentials；admin_auth 密码变更依赖 Core 重启，旧 key 仍兼容。
1. 全仓梳理 HTTP Client/SDK/transport 所有权、构造及关闭调用：共享连接由 Core 生命周期管理，带代理的专用连接由明确 owner 管理，初始化/探测/切换失败及 shutdown 必须关闭，不关闭仍在用的共享连接；旧模型 in-flight 请求结束后安全回收。保留官方 Mistral/Kimi endpoint 校验及现有凭证安全。不要为了抽象而新增多层工厂。测试重复探测、切换、失败、取消、并发及关闭次数（无 ResourceWarning/泄漏）。
2. Pi 仅用于确需多步工具规划的路径（普通聊天绕过），Python 继续拥有权限、预算、工具和最终输出；Node Worker 无凭证、无独立模型调用。梳理 Legacy/Pi 路由、重复成功只读工具抑制、回退边界、handshake 与进程身份、超时/取消/关闭、进程重启和跨用户并发。禁止在可能已产生外部副作用或不明付费状态时无条件回退重跑；保留必要的 RPC 校验和隔离，不为减少行数删除安全边界。输出必要模块职责与可删除重复代码清单，基于测试做最小简化，不重写 runtime。
3. 增加脱敏、可聚合的运行指标契约：直接聊天次数/实际 Pi run/Legacy fallback 原因、每轮物理请求次数、P50/P95 响应时间、预留及已知费用（分币种）、样本数量/时间窗、Worker restart/stale handshake；区分 configured/available/effective/actual path。若已有计量则复用，避免重复收集正文；测试普通聊天不计 Pi、失败/取消/回退统计正确。
4. 管理认证审查：保留 scrypt、私有文件、cookie/CSRF/same-origin/loopback；验证密码轮换后旧会话的明确失效语义（实现安全热失效或明示并强制重启流程），旧 admin key 兼容需独立审计/可关闭，不默认删除现有运维权限。测试旧会话撤销、错误凭证、限流、重启、CSRF、非本机访问、日志无凭证；如未发现其他漏洞，不虚构缺陷。

## S06 [DSH/P1] 管理台可靠性与运营易用性（Codex 接口冻结后）

1. 核查 web/src/main.ts 与所有 Vue 模板的 Element Plus 组件注册（包括 ElCheckboxGroup/ElSwitch），优先统一自动导入或完整显式注册，按实际项目结构选择，不同时引入两套方案。真实 Playwright 捕获 unknown component/console error，覆盖渠道勾选、开关保存、页面重载、日期选择，不只检查按钮渲染。
2. 按 S03/S04 API 显示可执行动作与明确阻塞原因；真实输入/选用/缺失素材数量、历史 partial、版本、时间窗、准确保守报价及剩余预算；币种金额以元/美元精确小数输入，提交整数微单位，禁止浮点误差、负值、越界与自动修改额度，保留历史账本币种。显示模型配置是否可用及授权，不把已配置 Key 当连通已验证。
3. 区分权限与运营开关：用户授权记录只读可核实，不提供伪造好友授权入口；独立手动投递与自动总开关/用户激活。合法运营操作接入后端受控服务（历史导入 dry-run/确认/审计、未出站失败恢复、合法已有作品预览/取消/手动投递），不直接改 SQLite；如未有安全 API 则标待实现，不前端绕过。
4. Runtime 面板按 S07 指标展示实际路由、样本/时间窗、Worker 状态和回退，不以 Ready 等同 Pi 实际使用。浏览器端测试登录、权限、日期预检、费用输入往返、可恢复任务、已生成/unknown 禁止重复、开关互不影响、账号隔离、错误显示及控制台无组件警告。全用隔离 fixture，无真实发送/费用。

## S08 [DSH/P1] 分支、版本与发布治理（只准备不直接合 main）

- 记录 main/D16/集成/W5/D17 精确 commit、merge-base、实际生产 immutable release、artifact manifest、运行配置版本和 DB schema；git log/diff 验证无遗漏的生产热修复，无实验混入、无凭证或私有数据提交。不要仅凭 branch HEAD 推断实际部署。
- 基于已审核 D17 核心与 UI 形成单一候选分支；生成 main 整合 PR/合并计划，保留历史，不 force-push、不删除分支。实际主线合并待用户确认；发布 tag/manifest 绑定源码树、锁文件、Node/uv 依赖、SillyTavern extra、Vue dist 及构建工具版本，排除研究/维护/验收工具与私人文件进入生产 artifact（必要维护工具独立版本）。
- 制定 CI 门禁：Python 受控测试、Ruff/format、类型检查适用范围、Pi TypeScript/worker、Vue typecheck/build、真实隔离 Playwright、迁移/回滚、secret/log safety、依赖锁/构建可重复性；不把 skip 或环境失败算 pass；记录命令、退出码、失败 nodeid 和基线比较。
- 写清每次生产变更与 Git commit、release、配置变更及回滚对应关系。禁止直接在线改代码、临时删除生产 skipped job、手工 patch venv 或未受控 SQL；确需运维通过审核维护入口及审计。核对现有运行进程/唯一消费者、两权威库路径、版本/备份与健康，只读不扰动。
- 提交 main 整合及发布计划，待审核后执行。W5/嘉然等新功能保持独立。

## S09 [DSH/P1] 全链路验收及最终审查

- 基于同一精确候选 SHA 和 artifact，在隔离双库/合成用户/假模型和渠道中执行全量与专项。完整链路：普通聊天→采集→归档→历史补录→日期预检→预算预留→fake 文章→管理端阅读→QQ/iLink fake outbox→回执→取消/撤权/forget；模型切换、Pi 规划/回退、Core 重启、失败重试/unknown、冷却、多分片、真实浏览器交互。确保两个用户、不同账号、不同角色/代数隔离，无交叉数据。
- 逐项对照 S01–S08验收；故障注入验证所有关键边界，既有文章/素材/授权/账本保留，未知请求和发送不重放；真实外部付费调用与真实文章发送0。记录实际执行，不仅复制旧报告。对历史数据盘点仅匿名聚合，无真实数据输出；已删除正文不可恢复。
- 迁移回滚：旧 schema→新→旧兼容或明示不可降级边界，使用隔离备份，恢复不能复活撤权或丢失新聊天；旧 runtime/候选依赖与 Native 实际 import/worker handshake 验证。候选构建和测试绑定相同 manifest，报告实际部署准备状态，不宣称已上线。
- 提交 `docs/validation/D17-reliability-audit.md`：每项缺陷定位、归属（DSH/既有集成/待证实）、重现、影响、修复 SHA、测试证据、未解决风险；附逐项验收矩阵、前后指标、分支合并计划、生产切换/回滚流程、必要用户批准项。同步 PROGRESS.md/TEST_REPORT.md。若环境限制，记录准确失败，不伪造通过、不擅自降低门槛。
- 最终 ChatGPT 审查通过后，另行下发 D17-P 生产部署任务：排空、权威双库一致备份、停旧唯一写者、迁移和发布、验证当前配置/健康/Pi/双渠道、失败安全回滚；真实用户体验或付费验收单独授权。当前任务结束时生产不变。

## 总验收 / 不通过条件

P0 权限、费用、日志必须全部有可复现修复和回归测试；所有已确认 P1 缺陷需闭合，未证实风险需有测试结论或明确边界。不得以“606 passed”等历史数字代替本轮测试；不要求人为达到某个测试数。若有实际漏采，区分源缺失、不可合法导入、代码漏采及界面误计；不承诺恢复已删除原文。禁止新功能膨胀、扩大权限、盲目增预算/上下文、直接清除失败或未知账本、强行 main/生产切换。所有无法完成项明确阻塞与下一步。