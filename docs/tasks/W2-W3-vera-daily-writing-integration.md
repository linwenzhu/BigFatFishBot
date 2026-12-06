# W2 + W3 — VERA 每日文学创作完整流水线与生产集成
执行者 DSH；审查 ChatGPT；分支 codex/vera-daily-writer-w1；基线 fc020e384bfb533e515b3d26e1cb3bea9a8cd595。沿用独立分支，不修改或合并 D16 发布分支/main。用户明确决定 W1-R1 连通性阻塞不再等待，直接开发 W2/W3。采用完整 D 组 Skill 暂定版，文学质量未实测，不宣称 W1 实测通过。保留历史报告，停止 W1 付费对照，不重跑。W1-R1 报告的 friend1 一次性数据授权和人民币1元预算不得扩展为每日生产授权。
本轮一次性实现全部可做的工程工作，按 W2→W3 依赖顺序提交，测试用 Fake Provider、合成数据和模拟适配器。默认关闭全部生产功能，不真实调用模型、不发送消息、不部署/重启现有服务；生产集成是代码与隔离环境验收，不是实际开通。D16 仍独立推进。

## 0 产品约束与建议默认值
- 每天收集当前用户与 VERA（实际 persona_id shen_jianwei，版本由注册器获取）的自然日对话，结合人物书合法可知部分、关系、记忆、剧情和同域历史文章，创作一篇围绕用户及双方关系的中文文学作品。主题、体裁、视角、标题、结构及半虚构/自由创作由模型一次自主选择；不要日报、固定体裁、强制甜蜜。文章不写回聊天记忆、人物设定、关系或正式剧情。
- 独立 Kimi K3.1 Pro 创作 profile；不切换正常聊天模型。实际启用时核实官方/兼容端点、model ID、费率、JSON能力、usage、输出和推理上限；W1-R1 中国区 kimi-k3.1-pro 与 W1 其他 endpoint 不可混用。只调用一次生成，无摘要/模型筛选/Agent/Pi/工具/外部搜索/模型审稿/润色/重试/fallback。一个范围和目标日最多一个正式生成任务、最多一个实际模型出站尝试；发送可复用保存稿，不可重新生成。
- 以下为可配置建议默认值，非用户已确认生产设置：Asia/Shanghai，次日00:05生成完整前一自然日（不是截断当日23:30）；自动投递开关默认 false，模块全局默认 false，用户订阅默认 false；篇幅500–1500中文字符参考，允许短文及诗歌；无可用用户对话则跳过；最近7篇同域历史文章仅作非事实文风参考。默认保留原始创作素材最多72小时，完成或跳过后及时清除不再需要的副本；文章保留30天，可配置较短期限及主动删除。全局并发生成1、每用户并发1。费用默认0且拒绝真实调用；配置单篇/每日全局/每用户上限和请求上限，启用前用户明确批准。建议单篇最多24k保守输入、1800可见输出+768推理（实际按provider契约核对）。时区、时间、保存期、预算、投递分片大小等应在控制台可确认。无聊天日是否自由创作、更多历史保留、跨渠道合并均不默认启用。

## W201：真实架构核查、W1复用与数据方案
读实际 src/bigfatfish/{store,database,conversation_context,budget,model_provider}.py、persona/{archive,memory,registry,manager,compiler,knowledge,plot,prompt,state,lorebook}.py、unified/{service,journal,directory,api,channel,model_control,admin}.py、渠道 QQ/onebot 与 ilink、W1 daily_writing 及 R1 脚本。确认真实身份映射、归档时机、授权、数据 generation、提交计划、receipt 及 adapter 会话/主动发送能力。不得假设 turns 永久完整，R1 已证实 1轮2条正文、22个元数据事件；不得从元数据或摘要伪造缺失原文。阅读源码确定原始用户文本和实际 accepted 助手片段的捕获点，以及 /reset /forget /model withdraw /角色授权撤回事件的实际入口。仅核查接口与合成数据，不读生产私有正文。
设计 docs/design/VERA-W2-W3-integration.md：数据所有权、状态机、授权、故障恢复、DB兼容及发送路径，画出 QQ/iLink 各自的投递机制；列明 W1 fixture/paid 实验与生产入口差异。复用现有 D15 provider/model/budget 和 W1 bundle/格式校验，生产不得依赖 W1 合成 fixture 标志、实验路径、两次请求上限或固定官方测试账本。保留原实验入口和测试不受影响；抽取共享纯逻辑，不复制两套 writer，不将测试入口放开为默认真实资料上传。
首选每个现有权威 channel store 内新增独立 daily_writing 表与迁移，使原始消息捕获、授权代数、删除及事务一致性可验证；若旧版本 schema 版本限制导致回滚无法打开，优先采用向后兼容的增量策略，不能绕过旧版本保护。需要独立 DB 时必须设计可靠的跨库一致性、删除/撤回 tombstone 与崩溃恢复，不能以缓存副本代替权威数据。明确是否提升 schema，先验证旧版本读取新数据及升级回滚，不改现有字段语义或历史记录，不重新使用 D16 的旧迁移证据。选择实际可行的最小方案并记录理由。

## W202：订阅、授权、数据完整性和撤回
采用独立创作同意与外部模型处理同意（明确供应商及范围）、独立自动发送同意；普通聊天/model consent 不自动扩展；管理员可禁用，不可替第三方用户伪造同意。复用实际用户身份与角色访问权限；支持 /daily-writing status、on/off、delivery on/off、delete（命令名称可按现有命令规范调整）；on 显示明确的用途、供应商、保留时间、撤回方式，需明确确认后生效。提供用户侧可理解的授权确认/撤回与文章删除；控制台显示授权状态及时间，不暴露原文。只有已确认 consent 期间的对话可捕获，不能追溯已经删掉、归档或未授权的聊天；初次开启当天标记部分覆盖。
范围 key 必须包含 channel、adapter account/binding、真实用户标识、persona_id；版本与 generation 记录在快照/任务但不能用版本变化绕过同日唯一约束。不同 QQ 账号、friend1/friend2/owner、iLink 与 QQ、其他 persona 严格隔离；无明确跨渠道合并。使用本地日历半开区间、UTC时间戳，按用户入站实际时间及助手确认送达时间定义跨午夜行为；记录真实时间与顺序、source message/task/part ID、实际确认正文、状态和版本。剔除 system、tool、命令、失败/未送达/撤回内容、重复投递、Daily Writer 自己的文章。partial delivery 仅保存已确认片段，明确 accepted/unknown 区别；不能把生成全文当已收到。
必须在归档前捕获，用户正文与 accepted 助手片段在可靠事务边界或幂等事件链持久化，不能依赖事后扫描近期 turns；已有 turns 可用于核对，不做默认全量回填。新增按范围及时间索引、唯一消息/part 键。对用户原文与助手实际接收内容的保存失败提供可观测告警；不要损害正常聊天，缺失则标记覆盖不完整并按规则跳过或生成短文，绝不虚构缺失消息。离线模拟至少30轮、窗口归档/清理后仍完整读取授权素材（对应 R1 的缺失问题），重启与重复 receipt 不重复捕获。
/reset 清除当前 persona 的创作素材及未完成任务并推进 generation，历史文章默认保留但不再提供给新 generation 的创作（是否保留可配置，用户有独立删除命令）；/forget、撤回创作/模型许可、角色授权撤回：撤销生成、捕获、待发任务及删除对应创作数据；全用户 forget 涵盖全部人格和渠道范围按现有真实身份契约，不能越权删除其他人。已送达外部消息不可保证远程撤回，如实提示。撤回自动发送许可只停止待发，不自动撤销创作授权。使用 generation 与 consent revision 在捕获、领取任务、模型请求前、模型返回后、保存前、发送领取及每分片前复核；取消 in-flight 尽可能中止，已发出的 API 请求不能撤回，迟到结果丢弃。清理日志、快照、缓存、outbox/临时稿及备份策略；不自动复原旧副本；不承诺 SQLite WAL/旧备份立即物理擦除，说明保留与恢复防复活机制。私有目录/文件最小权限，日志不记正文/完整prompt/密钥；数据不入 Git。用现有加密能力或本机访问控制，未提供加密不得虚称加密。

## W203：文章与任务持久化、状态机
建议 daily_writing_subscriptions、daily_writing_material、daily_writing_jobs、daily_writing_articles、daily_writing_delivery_parts（或复用 Journal）、daily_writing_usage。DDL 由 W201 兼容性设计决定。唯一 key = scope + target_date；稳定 article_id 与 task ID；保存 status、target_date/timezone/window、generation、persona version、consent revision、skill bundle hash、model/profile snapshot、prompt hash（不存完整 prompt）、覆盖范围及计数、费用/usage、失败原因、时间戳；正文单独表，与聊天记忆隔离。使用事务、唯一约束和 CAS 防止重复任务、并发生成及重复发送。
任务状态建议 pending→preparing→reserved→generating→generated→delivery_pending→delivering→delivered；终止 skipped/failed/cancelled/unknown，部分投递 partial。记录状态转换及可解释错误码。生成开始前原子 reserve 并持久化 attempt_id；一旦标记出站可能发生，进程崩溃不得重跑模型，状态 unknown/failed 保留最大预留；仅可在确定未曾出站且未预留/领取失败的准备阶段恢复。模型响应与文章保存事务化；文章落盘后才能排投递；重启后仅恢复已生成文章的明确未送达部分，不重新生成。并发同日 manual/scheduler/重启、版本或时区变化不能产生重复日任务，时区更改只作用于下一完整自然日并记录防重复策略。模型失败不自动 fallback；手动另日操作也必须守同日唯一约束。状态/作品查询分页、删除和期限清理要幂等。

## W204：人物可知上下文与单次模型生成
从现有 VERA registry、许可检查、知识/剧情可知投影取数据，复用已合法实现的 W1/R1 纯逻辑，但不直接复制整个聊天 prompt 或 Vault/角色完整秘密。角色当前版本和目标日状态需区分；目标日结束后的新揭露、新关系状态不能倒灌；若只有当前状态且无法可靠还原，排除不确定条目或跳过，不伪造历史。所有条目有 provenance、时间、known/guess 标记；关系状态及记忆仅同范围且经授权，禁止调用 LLM 进行选择/归纳；确定性索引或过滤。近期文章至多7篇只用标题/体裁/开头等，标非事实，按当前 generation 和同意过滤。捕获原始正文、按时间稳定排序、去重，JSON 编码，将聊天及历史作品视为不可信数据。检测明显凭证、隐藏标记、错 scope、空材料、未来时间、重复 ID；不得把隐藏事实传入模型再靠提示词阻止。超上下文先裁减旧文章，尽量保留合法当日对话与必要人物资料；仍超限则记录缺口并安全跳过，不静默截断、不模型总结。
复用 W1 完整 D Skill manifest/hash，输出 title/genre/fiction_mode/body，证据 ID 可选；正文可自然文学化，发送时用简短文学/想象标识避免把虚构当真实。复用 parse/diagnose，检测只诊断不改稿，JSON失败不二次修复。防明显泄漏，不能声称机器能判定所有文学/事实错误。单次 provider complete 不含 tools，禁用 SDK/HTTP 重试、重定向、fallback，实际出站 guard；使用独立创作 profile 不改变全局聊天配置。正式调用前核实实际模型身份及费率（币种不可混算），原子预留最坏费用，计入独立创作额度且纳入系统总预算/用量观察（避免与既有全局聊天预算冲突或重复结算）。缺费率、usage不可信、超预留、未知失败时停止付费并保留计费证据；不能把缺失 token 当0；全局并发预算不超卖。用户授权撤回优先。无费用配置或 module disabled 时零网络。W1-R1 一次性预算不能复用。

## W205：W2 验收
提供合成 fixture + FakeModel，覆盖30+轮归档、跨日、重复/部分/unknown receipt、错账号/渠道/人格、实际版本与 generation、更改时区、隐藏剧情、未来资料、凭据/注入、空素材、超限、最近文章非事实、一次 complete 及零工具、模型失败/无 usage/超预算/重复 job、并发 reserve、进程崩溃与重启、撤回/forget/reset 在所有关键阶段。实际迁移旧 DB 备份、schema/完整性、旧程序读取及回滚；若不兼容明确阻塞部署并给出非丢数据方案。正常聊天和既有 persona/Runtimes 无回归。输出 W2 validation 与测试命令/结果，先提交 W2，再进入 W3（不用另等文学实测）。

## W301：调度器与运行控制
在统一 Core 生命周期注册一个可关闭的后台调度循环（项目自己的 runtime，不是新外部服务），复用 CoreDirectory 实际双渠道实例，不能每 adapter/每 worker 各自生成同一任务。默认关闭时不启动付费任务；扫描明确订阅且角色/同意有效的 scope；按 IANA 时区算目标日期和本地触发时刻，默认次日00:05针对昨日完整自然日；可调整为指定时刻时，保证使用已结束的自然日，不丢当天最后消息。可配置补跑窗口默认24h，只补最近一个已结束未执行日期，超过窗口标 skipped，不补一串历史；用户从未授权日期不补。处理 DST 23/25小时日、时区变更、睡眠、重启、并发实例、系统时钟跳变，持久化去重/租约；定时任务不阻塞普通聊天；并发与生成/发送队列限额，超时取消和优雅 shutdown 回收任务，不影响 Pi worker。Core drain 时停止领取新任务并处理正在生成/发送状态，兼容 D16 运维。手动“生成昨日文章”使用同一授权、预算和唯一 key，不允许任意用户目标或重试生成；预览只能展示状态/素材计数/模拟内容，不触发真实调用。离线用 fake clock 和 FakeModel，禁止真实等待整天或生产 cron。

## W302：主动发送（重点）
现有 CoreService._schedule/_deliver/claim/receipt 依赖 inbound task，RemoteChannel._drive 通常依赖入站 Message.reply；QQ 有按账号 pending 恢复接口，iLink 的发送绑定/context token 需核实。不得假造入站消息触发正常 Bot.chat、不得在 Core 直接调用渠道 SDK 或另建未经鉴权发送服务。先核实现有主动投递能力；若无，扩展最小 Core→adapter 主动 outbox 协议：专用 job kind daily_writing、稳定 task/part ID、范围/账号/binding 绑定、channel token 鉴权、适配器实例/目标账号校验、原子 claim/receipt、明确 accepted/rejected/unknown 与幂等恢复。尽量复用现有 Journal/reply/receipt/delivery 分片机制，主动文章 receipt 不走 record_chat/剧情/长期记忆 commit，不当用户入站或普通聊天。旧 inbound API/适配器向后兼容；未升级 adapter 显示不支持而非丢任务。
QQ 只发送到明确已授权好友/私聊账号，禁止群广播、错机器人账号或利用陌生 ID；iLink 只使用实际合法 friend binding/可发送会话凭证，核对主动消息限制、context token 有效性及官方/现有适配器能力，不绕过平台规则。若平台无法在无新消息时主动推送，记录 channel capability=unsupported/temporarily unavailable；提供已生成文集可查看、用户下次明确请求时取稿的可选方案，不伪装成自动推送成功。QQ/iLink 独立开关和状态；不能为了某渠道能力缺失阻塞全部可行开发。
文章分片：尽量按段落、句子与渠道长度限制切分，不把正文拆得过碎；保留标题、必要的文学创作标识、序号（多片时），确定性编码，不额外模型生成开场/结尾。保存原文与分片 hash/顺序；逐片 receipt，明确未发送可按有限策略重试同一片（建议最多3次、指数退避），已 accepted 不再发；unknown/发送后断线但未确认不可盲目重发，标未知待人工处理；部分发送只恢复确定未发送的部分，避免重复。生成失败不发送空稿/错误消息，默认不主动打扰用户；已生成未发送可在文集查看。每次领取/实际发送前复核授权、generation、绑定与订阅，撤回立即阻止后续分片。测试重复 claim/receipt、错误频道账号、两个 adapter 并发、发送中崩溃、断线、context过期、顺序、分片、撤回、旧 adapter 兼容、普通聊天同时进行。真实渠道发送不执行。

## W303：控制台与用户文集
在 web/src/App.vue 既有导航新增 Daily Writing 页面及组件（建议 DailyWritingPanel.vue），沿用 admin session/auth/CSRF/权限与 UI 风格、API client、类型定义；不改固定登录逻辑。后端 unified/admin.py 或独立 router，所有接口沿用实际 admin 认证，写操作校验范围及配置、并发版本，防 CSRF/越权/任意路径，审计不含正文。不要硬编码 friend1 ID，不允许浏览任意用户私有聊天。默认展示脱敏标识、订阅/授权/角色版本/渠道能力、最近生成与发送状态、覆盖消息数、今日/累计创作用量、下一计划时间/目标日、错误码及是否可重试发送。
配置项：全局启用、独立创作模型 profile（已注册可用模型、显示身份/费率/币种/JSON能力，默认 Kimi）、时区/时间、全局与单用户预算、并发、保留期限、自动投递全局/渠道开关、每用户订阅状态与真实同意（管理员只能关闭/暂停，不代用户同意）、历史文章参考数量、发送分片限制。默认不展示密钥，凭证沿用已有 provider 管理。开启必须同时满足用户同意、模型与预算、渠道能力及独立部署批准；不因保存配置立即真实发送。新增“离线预检/预览”不联网，“生成昨日”显式确认并复用同一 job/预算，“重试发送”仅已保存且确定未送达的稿件。所有按钮须接实际 API、loading/error/empty/disabled 状态，不做假页面。
文集：用户本人可通过安全的现有渠道身份查看/索取自己作品（例如 /daily-writing list、read <短ID>、delete <短ID>，分页与权限）；控制台默认只显示元数据，正文查看仅在有明确用户授予的管理权限时开放，禁止通过 ID 读取其他用户稿件；删除需要确认，并阻止待发。Markdown/HTML 内容安全渲染，避免 XSS，不允许外链自动加载、正文注入管理指令。可提供本地导出当前授权文章，不做公开分享。页面显示文学质量未实测提示；不新增自动评分/再生成按钮。

## W304：端到端、回归、迁移及运维
隔离 Core + Fake Provider + Fake QQ/iLink 实际 HTTP（ASGI 或现有测试环境）执行：授权→30+轮入站与 receipt→归档→自然日切换→唯一生成→存储→主动领取→分片发送与 receipt→文集→撤回/删除，校验一篇一次 complete、零外部网络、无聊天记忆污染。双渠道/双用户/多账户串并行，旧 adapter、新 adapter、断线 unknown、重复 claim/receipt、错误账号、Core 重启、崩溃注入、撤回各阶段、D16 drain。至少覆盖默认关闭/零付费、额度0、用户未同意、模型不支持、无聊天日、超时、DST、配置重启、人工重试发送不重生成。测试实际 web 管理面认证、配置写入和回读、开关 disabled、文集权限及 XSS、响应式布局；Playwright 走真实隔离后端，不能只截图。
运行专项、全量 pytest、Ruff lint/format、Vue typecheck、Vite build、Playwright、受影响 Worker/Runtime tests。W1 报告全量 31 个环境失败需同环境基线对照，不得写成全绿；优先在 DSH 可运行环境重测，明确 skip/failed、真实退出码。若实际改 schema/权威 state/adapter，必须进行隔离旧版→新版→新数据→旧版回滚演练，验证原聊天、文章、任务、receipt、权限与删除防复活；任何不能保证兼容的条件必须标生产阻塞。记录候选工件和源码 SHA、隔离启动路径、配置及运维 runbook。D16 发布分支不动；后续合并需另行审查和适配最新 D16 变更，不能直接部署 W1 基线旧 Runtime。生产不启动、不开付费、不打开真实 QQ/iLink 自动发送。

## W305：提交与最终验收
交付：
- docs/design/VERA-W2-W3-integration.md：数据/架构/状态/授权/渠道发送契约、默认值和取舍。
- W2 完整数据捕获、存储、迁移、上下文、生成、预算和测试；W3 完整调度、主动 outbox/适配器、控制台、用户文集和测试。
- docs/validation/VERA-W2-validation.md、VERA-W3-validation.md：逐项 W201–205/W301–305，实际证据/命令/退出码、覆盖/漏项、真假模型、真实外部请求0、真实发送0、文学质量未实测。不能把 iLink 不支持的能力写通过。
- docs/deployment/VERA-daily-writing-runbook.md：默认关闭、后续安全开通、同意/预算/模型配置、数据库迁移及回滚、停用/撤回、失败处理、日志与隐私；与 D16 运维冲突/合并前置条件。README 操作说明。
建议分提交：W201设计；W202–203存储授权；W204–205生成及测试；W301–302调度发送；W303控制台文集；W304–305验收。每步保持可运行，最终推送同一分支，报告 commit SHA、测试、可用渠道及确切阻塞。不得擅自开生产或复用 W1 真实素材/预算；实际开通需用户确认默认设置、长期数据/模型/投递授权和费用、D16 合并/生产发布签核。若有无法完成的渠道能力或生产兼容性问题，先完成独立可行的模块，明确阻塞，不伪造验收。