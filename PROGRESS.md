- 2026-12-07：写作预算调至5元、上下文128k；QQ 12-06 324条 reason=null；清除 skipped job；未生成/发送。
- 2026-12-07：压缩提示时间使 324 条 bound 68,515→63,007，费用 0.994 元<1；QQ 12-06 预检 reason=null，清除 skipped job。
- 2026-12-07：修复 context_over_budget（24k→64k）并清理2条未调用模型的 skipped 任务；QQ 12-06 324 / 12-07 50 预检 reason=null。
- 2026-12-07：修复历史 VERA 版本兼容，QQ 12-06 324 条及 12-07 50 条预检 reason=null；当前人物书生成、原始版本保留；无生成/发送。
- 2026-12-07：friend1 质量语料授权并写入 quality_permission；历史质量记录 0，现有 2 条正文已是写作素材；未来聊天可采集。
- 2026-12-07：用户授权质量语料用于创作，导入 QQ 338 条；QQ 12-07 50 条可用、12-06 324 条旧版保留但版本不兼容；iLink 2 条。
- 2026-12-07：W4-R2 全源审计/补录与 A1 授权补齐：合法素材缺口0，QQ36/iLink2，重复删除1；Kimi 写作 model_consent 已补；自动仍关。
- 2026-12-07：完成 W4-R1 历史素材补录：QQ 12-07 37 条、iLink 12-06 2 条；修复日期过滤；dry-run 幂等；未调用模型/未发送。
- 2026-12-07：诊断手动创作禁用原因为 material_unavailable（授权后无新聊天）；开启文章投递总开关，UI 改名并显示禁用原因，auto 仍关闭。
- 2026-12-07：开通 QQ owner 与 iLink friend1 的 W4 创作/采集/手动推送订阅，自动推送保持关闭，预算 1 元不变，真实生成与发送 0。
- 2026-12-07：用户授权 1 元人民币后开通 W4 Daily Writing（enabled=true，CNY 预算 1 元，auto/capture/delivery 关闭，真实请求 0）。
- 2026-12-07：W4 生产部署完成（候选 65fc27b2，606 Python/62 专项/3 Native/2 每日创作 Playwright；Daily Writing 关闭，真实模型与发送 0）。
# 项目进度

## W8 文学素材架构

- W801–W805 完成 Chat、Memory、Literary、独立素材缓存、两阶段授权/预算、双渠道离线测试及盲评费用提案。
- 分支从实际 W7 生产源码 `3e7e2a2` 建立。真实付费与投递均为 0，候选等待核心审查。 [核心记录](docs/validation/VERA-W8-core.md)

## VERA Daily Writer 1.2.0（2026-12-07）

- 第三人称限知默认以沈见微为焦点。QQ 和微信各自保存用户叙事偏好，Kimi 与 Mistral 共用。排队时固定人称与 Skill 版本，保留既有作品及 W5 样稿回放。 [验收记录](docs/validation/VERA-W5-narration.md)

## VERA 文学创作 W5

- 管理台支持每次手动创作选择 Kimi K3.1 Pro 或 Mistral Large 4，两者加载完整 Skill 1.1.0。Mistral 发出请求前检查独立授权，并与 Kimi 共用既有预算。[验证与发布说明](docs/validation/VERA-W5-model-choice-release.md)
- 新版 D 组以情感和关系节点重组对话，并保留旧版重放路径。隔离对照新增 Kimi 原生和 Mistral 原生两组，五组均通过 HTTP Mock。
- [W5 验收](docs/validation/VERA-W5-literary-transformation-mistral-pilot.md) · [五篇人工合成样稿](research/dialogue_quality/w5/offline-anonymous.md)

## VERA 每日文学创作 W4

- 指定日期生成与投递、逐用户激活、iLink 条件发送、人民币计费、W3 迁移及 D16 集成候选已实现。
- [W4 验收](docs/validation/VERA-W4-validation.md)

## VERA 每日文学创作 W2/W3

- 完成独立授权、归档前正文及正式 accepted 回执留存、固定 D Skill 单次创作、跨日调度、QQ 主动投递和本人文集。iLink 当前支持主动取稿。管理员可管理配置、预检和停用订阅。
- 通过实际 V11 源码升级回滚演练、26 项专项与旧人格合并回归、20 项 Pi Worker 测试。全量失败集合与同环境基线相同。
- [架构](docs/design/VERA-W2-W3-integration.md) · [W2 验收](docs/validation/VERA-W2-validation.md) · [W3 验收](docs/validation/VERA-W3-validation.md) · [部署与回滚](docs/deployment/VERA-daily-writing-runbook.md)

## VERA Daily Writer W1

- 完成固定上游源码核对、原创创作 Skill、确定性材料和有效范围校验、单次 D15 生成原型、独立费用账本和盲评打包。真实模型零请求，先等独立费用和文学质量审查。
- [研究](docs/research/VERA-W1-skill-source-review.md) · [设计](docs/design/VERA-daily-writing-w1.md) · [验收与费用](docs/validation/VERA-W1-validation.md)

## D16 Pi Agent Runtime 候选（2026-12-06）

- 固定 Pi Agent Core / AI **1.8.0**（MIT，Node ≥22.19）；新增常驻 Node Worker、Python 双向 JSON-RPC Bridge、Model/Tool Gateway、Runtime 选择与 Legacy/Pi 切换。
- Pi 只替换 `Route.plan` 的工具规划循环；普通闲聊、确定性工具、SillyTavern/Legacy 人格、D15 Provider、预算、记忆、权限、渠道均不变。
- 默认 Legacy，未启用 Pi，未部署生产。离线新增 Pi Worker 20 项、Bridge 32 项、Python Runtime/管理测试；全量 537 passed / 4 skipped。
- 真实 Provider/付费对照、真实网页、浏览器 RuntimePanel、手机送达待独立验收。[调研](docs/research/R14-pi-agent-runtime.md) · [设计](docs/design/D16-pi-agent-runtime.md) · [验收](docs/validation/D16-pi-agent-runtime.md)

## D15 模型供应商与时间感知合并

- 将 DSH 的时间感知分支 `3279f24` 合入模型供应商分支 `9a42f63`，纳入 SillyTavern 上下文预算热修。保留两边的角色历史和发布记录。
- 本次验证使用本地测试及模拟模型接口。生产发布另行审批。

## D15 模型供应商架构及 Mistral

- 生成适配器移入统一注册和配置。保留旧 DeepSeek、Kimi 默认配置，接入通用 OpenAI-compatible、多实例配置和官方 Mistral Large 4 / Small 4。
- 动态管理页、账户目录验证、双渠道全局显式切换和回退、独立服务授权及每次调用费率快照已完成离线验证。生产仍使用现有 DSH 程序及角色版本，发布需独立审查。
- [耦合审计](docs/research/R13-model-provider-architecture.md) · [架构](docs/design/D15-provider-architecture.md) · [开发及迁移](docs/design/D15-provider-development.md) · [验收](docs/validation/D15-provider-architecture.md)

## D15 时间感知 V1（2026-12-06）

- 新增程序生成的时区感知时间上下文：当前时间/星期、用户时区、上一次对话时间与间隔、跨自然日数量、实际传入模型的历史时间。历史相对日期按该条消息的本地日期解释；现实跨日不自动推进虚构剧情，未确认计划不当作已发生。
- 历史时间优先使用 `inbound_tasks.created`（接收时间），无法匹配时回退 `conversation_events.created`（回合提交时间）；无可靠时间显示“时间未知”。未新增数据库迁移。
- Legacy、SillyTavern Native、SillyTavern fallback 三条路径均注入最终消息；时间块作为运行时 system 数据，不进入聊天正文、历史、记忆或质量记录，不新增模型调用。
- 本地 330 项测试通过（新增 T01–T15 共 21 项）；真实 SillyTavern Native 合成编译捕获 36 条最终消息。15:13 已发布生产，VERA v13 15:14 热加载；15:20 修复 ST 必填字段裁剪并发布 2872f14。 [设计](docs/design/D15-temporal-awareness.md) · [验证](docs/validation/D15-temporal-awareness.md)

## VERA v11

- 将生产中的 v11 按原字节同步到角色卡。作者仅修改了角色版本号和成年虚构亲密场景的 `voice` 段落。上版 v10 按原文件归档，热加载脚本支持核对两版。

## VERA v10 亲密场景文风

- 调研两个上游并固定源码版本。改写原 `voice` 的成人场景末段和相关动态示例，将明确的场景输入与普通情话、撒娇区分开。
- 北京时间 2026-12-06 01:05，生产热加载 v10，保留 v9 回退。[调研](docs/research/R12-vera-intimate-scene-style.md) · [差异](docs/design/VERA-v10-scene-style.md) · [对照](docs/validation/VERA-v10-scene-style.md)

## VERA v9 亲密场景表达

- 合并角色卡中重复的边界说明，保留成年虚构场景中的自愿参与和暂停规则。增加沈见微在亲密场景中的主动表达和连续接话示例。
- 北京时间 2026-12-06 00:35，生产 Core 热加载 v9，保留 v8 归档。QQ 已观察到 v9 生成并获平台受理。[验收](docs/validation/VERA-v9-intimate-voice.md)

## VERA v8 感情与欲望

- 在 v7 私聊口吻上调整恋爱节奏。VERA 可以直接表达好感和主动邀约，对成年 Omega 有明确的性吸引，也会表达发生性关系的意愿。
- 更新当前角色卡和场景示例，保留 v7 归档。[设计](docs/design/VERA-v8-direct-attraction.md) · [验收](docs/validation/VERA-v8-direct-attraction.md)
- 北京时间 2026-12-06 00:17，生产 Core 从 v6 热加载 v8。微信与 QQ 均有 v8 生成和平台受理记录，生产保留 v6 回退文件。

## VERA v7 私聊表达

- 照晚撒娇、讨夸和寻求陪伴时，沈见微可以自然地自称「姐姐」，接梗、直接夸或顺口哄一句。固定示例演示简短回应和连续两轮接住讨夸。完整 v6 归档供热回退。
- 微信与 QQ 共用 v7 候选。发布采用既有 Core 的人格热加载。[设计](docs/design/VERA-v7-warm-voice.md) · [验收](docs/validation/VERA-v7-warm-voice.md)

## D14-M-FIX01 LLBot 签名恢复（2026-12-05）

- 以 `a5f0842` 为基线单独处理 QQ 网关。故障分两段：12-04 16:56 签名续期失败（`online authorization or account binding required`），12-05 20:18 重启后固定在初始化阶段报 `malformed response: invalid environment acknowledgement`，其后的 `sign not initialized` 均为次生错误。
- 根因为协议插件 1.0.5 的 linux-arm64 原生模块误判签名服务的环境绑定应答。原生模块隔离 A/B 探针在同一 token、同一 machine guid 下对照：1.0.5 带 uin 初始化 3/3 失败，1.0.6 3/3 通过；无 uin 的实例一直可出二维码，与故障现象吻合。
- 生产只做两处最小变更：插件 1.0.5 → 1.0.6（官方 release，摘要核对），`manager.json` 停用 `default` 重复实例。镜像 digest、容器参数、Core、微信、LaunchAgent、数据库与人格均未改动，Core 和微信进程未重启。
- 20:39 恢复：签名初始化通过，存档会话直接恢复，`Online registered!`，OneBot 3001 启动，Adapter 自动重连，`unified-ops.py health` 报告 QQ 与微信同时 online。两库完整性与外键检查通过。
- 20:44 起恢复后真实 QQ 私聊连续问答，恢复后约 1 分钟 6 轮、13 片全部受理（拒绝与 UNKNOWN 均为 0，无重复），入站、生成与出站闭环，计数随后继续增长。`/status`、`/model` 命令级与手机显示由作者复核。[设计](docs/design/D14-llbot-maintenance.md) · [验收](docs/validation/D14-llbot-sign-recovery.md)

## D14-M Kimi K3.1 Pro（2026-12-05）

- 以 `1903297` 为基线，完成官方标准版和第三方显式兼容配置、统一模型管理、预计费用、双端设置持久化及 DeepSeek 回退。角色及原生 Prompt Manager 沿用 D14。
- Kimi 单独处理授权、思考正文隔离、DeepSeek REST 凭证独立及旧版 SQLite v11 回退已验。生产 `3614b03` 继续使用原配置。真实请求等待本机凭证和试验额度，生产切换独立审批。[设计](docs/design/D14-kimi-model-provider.md) · [验收](docs/validation/D14-kimi-model-trial.md)

## D13 收尾与 D14 质量管理（2026-12-03）

- 统一正常和异常恢复路径的质量记录规则，检查部分受理、去重及撤回。管理台增加质量总览、审核、受控导出及可追溯候选；动态表达检索仅做离线对照。
- 正式迁移方案保留各渠道的原始 SQLite、管理员、输出上限及私有剧情目录。上线证据、运行提交和手机版验收状态独立记录。[D13 演练](docs/validation/D13-migration-rehearsal.md) · [D14 验收](docs/validation/D14-quality-platform.md)
- 第一次切换因 QQ 签名续期失败回退。作者恢复授权后，`3614b03` 已正式接管微信与 QQ。统一 Core、微信三路、QQ 一路和质量管理台均已核验。两端原库与新停服备份通过完整性、外键和 14 张关键表双向内容核对。新版手机收件待验。

- S0：工作区确认，macOS arm64、Python 3.12.14、uv 0.12.7 可用。完成两个微信仓库源码静态调研。真人扫码、收发和两账号隔离待现场验证。
- S0 环境验证：锁定 42 项依赖并完成安装，成功导入 OpeniLink、aiohttp、aiosqlite。
- S1：DeepSeek 异步客户端通过 5 项 HTTP 模拟测试。真实模型请求待配置 API Key。
- S2：统一消息、按用户调度、SQLite 对话核心完成，Ruff 检查和 3 项调度测试通过。
- S3：iLink 扫码、手机 PIN、发送、游标和微信客服回调完成，6 项渠道模拟测试通过。真人微信验收待授权。
- S4：审批、封禁、管理员鉴权、持久去重、用户限流、用户内顺序和全局模型并发均通过行为测试。
- S5：记忆压缩、偏好、/reset、/forget 与授权重置通过自动化测试；在线 SQLite 备份可独立打开并通过完整性校验。
- S6：修复 iLink HTTP 状态异常的退避路径，验证退出信号、终端全链路、UTF-8 分段和默认隐私说明。
- S7：完成 macOS、数据库、微信验证与 Linux 部署脚本以及 systemd、反代示例。目标目录已安装锁定依赖，24 项测试和 Ruff 全部通过，实跑本地启动与备份。
- 真实 iLink 二维码接口返回 HTTP 200 和所需字段。真人扫码及微信收发、真实 DeepSeek 调用、Linux 上线待现场验收。操作步骤见 README.md 与 TEST_REPORT.md。
- 交付复核：新增 iLink 双账号凭证与游标重启恢复测试，25 项通过；锁定发布安装和 CLI 入口可用。

## 普通微信和 QQ 专项调研（2026-11-29）

- 项目验收改为两条独立普通账号上由两位好友直接加号、私聊及收发。完成本机微信/QQ/App 架构、权限及 ARM64 Linux 容器预检。
- 微信拟验证 macOS AX 路由，Windows wxauto4 为备用；当前无稳定身份及台前/恢复实测。NapCat 官方公开项目已结束，保留 OneBot 11 接口设计，LuckyLillia v9 作为待核验候选。
- 平台许可和用户授权仍待确认，QQ 还需核验真实运行组件来源。未启动实号试验。详细候选与验收矩阵见 docs/channel-feasibility.md。

## iLink 正式验收与 QQ 供应链探索（2026-11-29）

- 正式验收优先 iLink，普通个人微信调研暂停。现有 DeepSeek Key 已通过真实 API 测试，.env 权限修为 0600。用户扫码并确认真实 pong，真实管理员和两轮回忆已通过。
- iLink 后台服务在 Mac 实际退出并重启，沿用凭证。仅对该进程制造一次 TCP 连接失败，验证自动退避和真实轮询恢复。正式服务使用 macOS 用户登录启动配置。第二个微信账号、微信端默认阈值记忆压缩、企业微信客服及整机重启待验。
- 隔离临时 SQLite 用真实 DeepSeek 验证人格、压缩回忆和双测试用户隔离。
- LuckyLillia 两个固定版本 npm 包已核对 SHA-512、声明的发布来源及原生架构。0 条 npm 已知公告不覆盖原生组件。补充 Lagrange、acidify、SnowCatQQ，保留 OneBot 11，暂无获准且达到安全门槛的 QQ 实号网关。
- 详见 docs/wechat-live-acceptance.md、docs/qq-gateway-security-review.md 和 TEST_REPORT.md。

## 微信多人验收与 QQ Milky 审阅（2026-11-29）

- 根据腾讯官方协议实现异主实名票据、好友扫码、可选 PIN 和原子凭证持久化。新版后台独立管理每个 iLink 账号，支持加入和续期时只切换该账号。
- 两个微信账号已真实绑定并连入同一后台，两台手机分别验证四轮真实 DeepSeek 私聊和上下文隔离。两路重启复连通过。修复压缩遗漏用户明确要求记住的代号后，用两份专项聊天复验独立长期记忆。验收状态见 [微信多人验收](docs/wechat-multiuser-acceptance.md)。企业微信客服共享链接仍待实际主体与公网配置。
- QQ 已审阅 acidify/Yogurt、Lagrange.Milky 和 LuckyLilliaBot 分发链。优先核查 acidify/Yogurt，备用 Lagrange.Milky。平台许可和外部签名仍阻塞实号试验。详见 [QQ Milky 调研](docs/qq-milky-research.md)。
- 全量自动化 30 项通过，Ruff lint 和格式检查通过。见 [测试报告](TEST_REPORT.md)。

## Persona System 第一阶段（2026-11-29）

- S0 以 `c99c895` 为基线建立独立分支，完成消息、存储、模型和微信通道审查。已确认原始工作簿 17 个工作表和可填写列。设计见 [人格系统](docs/persona-system-design.md)。
- S1 实现版本化 JSON 配置、Pydantic 校验、原子式目录重载、默认助手及两个显式开启的测试人格。
- S2 完成用户人格选择、公开查询、重启恢复及管理员启用、禁用和配置重载。选择和配置管理由程序鉴权。
- S3 实现 SQLite 版本迁移与迁移前备份。对话、偏好、摘要及状态按用户与人格隔离，`/reset` 作用于当前人格，`/forget` 清除所有人格个人数据和同意记录。
- S4 上线分层 Prompt Builder，在共同安全规则下固定保留核心与语言。场景、样例和历史按相关性及预算选用。角色可限定采样参数和输出上限。
- S5 实现可配置情绪类型、输入触发、强度限幅、保持与恢复。状态按用户与角色保存，写入与成功对话共用事务。
- S6 实现可配置的关系阶段、熟悉度、信任、互动习惯和边界，以及独立剧情阶段。明确条件才推进状态，重复规则和聊天次数不会自动提升关系。
- S7 42 项自动化回归通过。真实 DeepSeek 已复验三种人格差异及私有摘要在重开数据库后召回。真人微信验收与线上部署独立安排。
- S8 完成首次及增量工作簿导入、字段类型与冲突报告。以原始空模板实测，无作者字段进入角色配置。45 项回归通过，生产迁移仅在私有副本演练。
- 两个真实 iLink 账号均完成隔离环境切换。主人的手机确认同人跨人格记忆隔离和切回召回。普通用户的管理员命令真人复验暂缓，好友的真实模型问答待补。原版服务已恢复。

## Persona System 第二阶段（2026-11-29）

- S9 完成人格编译和审核。自然语言规则附原句和单元格，保留完整作者原文并检查缺项、冲突和版本。
- S10 固定核心和风格的预算独立分配，增加按层注入和脱敏提示词追踪。
- S11 采用本地 BM25、中文概念别名与追问补全，角色知识索引和用户记忆各走原有授权边界。
- S12 为显式配置的情绪事件增加单次 JSON 回复和状态建议，校验证据、阈值、冷却及衰减后才保存。
- S13 关系由有证据的去重事件驱动，加入舒适度、称呼、冷却和矛盾与修复规则，旧状态按新版可用阶段衔接。
- S14 配置微信表达、口头禅频率及自然分段，复杂问答、原样输出和代码保留原有格式。
- S15 建立工作簿与 JSON 人格评估，报告保留断言、人工证据、实际回复及可选模型意见。
- S16 SQLite v2 保留迁移前备份，增加每日原子额度和费用保护。修复 DeepSeek 结构化回复为空时的多轮回退。完整回归 63 项通过，8 项真实模型合成用例复测通过。真人微信和生产部署依用户选择延后。

## Persona System 第三阶段（2026-11-29）

- S17 在独立分支复测 63 项基线，归档随附调研，修复关系事件、作者设定索引、动态提示输入上限与空回复结算。
- S18 编译结果保存角色卡字段引用和世界书范围，每个作者字段、样例单元格及审核规则均有覆盖路径。
- S19 引入独立作用域的分层记忆、旧摘要溯源迁移及用户管理命令。更正和删除同步清除可能复述旧事实的衍生会话。
- S20 保留核心、近期历史和当前输入的预算，相关世界书、分层记忆、样例按需注入。新增来源及裁剪追踪。
- S21 开放上下文、可过期的自然语言状态及旧数值模式。新角色默认由 LLM 理解情绪与关系，兼容旧配置显式状态规则。
- S22 分段提取原句事件、工作记忆与可追溯推断，在同意、来源和作用域均有效时原子保存。短期条目到期隐藏，删除后旧候选不可回写。
- S23 完成四组 30 轮真实合成对照及各 100 轮离线管道测试。确认世界书和分层记忆收益，并定位普通代号拒答及分段归档重试问题。
- S24 保留 B 为默认，归档两次定向实测、原文调研及全部文档。线上服务、生产数据和真人验收保持隔离。

## Persona System 第四阶段（2026-11-30）

- S25 SQLite v4 增加稳定事件、已知依赖边和数据代次。全量记忆召回覆盖最早记录。验证旧版备份、定向更正、全局限额以及部分发送失败。
- S26 归档同时核对双方原句，区分事实、共同事件、剧情及推断。接入来源查询，完成 1,000 与 10,000 条中文合成基准及 FTS5 对照。
- S27 只读检查正式工作簿结构和跨表引用迹象。公开导入、编译、评估均在读入内容前停止。公开角色配置和作者剧情库分别校验。
- S28 按用户与人格保存已核实线索、发现及可错猜测。用四类合成主题覆盖未知、发现、重启及用户隔离。真实 DeepSeek 首轮揭晓后两次未能复述授权事实，补主题与证据标识后同组 9 项复测通过。
- 生产数据库和现有微信服务均保持隔离。正式角色仍待单独审核与导入，第四阶段没有真人微信证据。详见 [测试报告](TEST_REPORT.md)。

## Persona System 第五阶段（2026-11-30）

- S29 保留作者授权，增加自然声明、待核线索和多事件印证。按范围遮盖未揭晓表达，保留其余正常聊天。
- S30 SQLite v5 保存归档进度。低预算、失败、部分归档和重启均保留未处理内容。剧情上下文按相关度、时效和可用预算选取。
- S31–S32 只读审核 VERA 工作簿，在私有目录生成可导入工作簿、审查报告、正式角色和剧情配置，使用隔离数据注册。
- S33–S34 执行两轮完整合成实验，保留实际回复及模型局限。针对旁白、确认词和虚构日程进行定向优化。
- S35 完成独立分支和脱敏报告，正式微信上线和真人测试等待作者确认。

## Persona System 第六阶段（2026-11-30）

- S36 保留精确匹配与作者授权，增加作者锚点限定的语义线索建议和程序校验。仅经验证的当轮线索进入临时视角，回复完成再记入独立剧情。
- S37 复核本机正式资料，明确经济动机、开局角色认知及世界书；保留昵称、乐谱、暂定对象和相关原件的作者确认项。公开角色 JSON 和脱敏工作簿发布为 V2。
- S38 增加分模块上下文估算、数据库及配置加载状态、接口计时和失败、归档积压与失败计数。按作者许可将既有好友账号临时交给隔离 VERA 后台，正式服务的其他账号继续运行；等待好友确认收到真人回复。

## Persona System 第七阶段（2026-11-30）

- S39–S40 增加独立质量同意、反馈、撤回、导出和本地分析；VERA V3 主动表达保留角色边界。
- S41–S43 增加可选意图和剧情更新、稳定来源、拒绝及自然线索撤回。完成有限的真实模型对照。
- S44–S45 统一运行架构、私有授权及版本管理，保留现有默认助手。
- S46–S48 以真实一致性副本完成合并与重复演练，确认三账号角色和 LaunchAgent 草案。等作者批准后才能最终合并 main 与切换服务。

## 第八阶段 Agent 工具与事实可靠性（2026-11-30）

- S49–S52 将工具路由、Registry、Executor、六种只读工具及 DeepSeek 真实能力验证接入原有机器人。
- S53–S60 加入限次模型规划、逐层权限、证据作用域、来源追踪及防污染措施。普通闲聊继续沿用原请求路径。搜索来源与质量记录沿用各自的同意和保留规则。
- S61–S62 使用独立工作树、合成 SQLite v7 数据和公开问题进行迁移演练及真实对照，收紧证据不足时的回答。已保留发布步骤及真人验收清单。生产继续运行原提交，尚未开展真人微信工具验收。

### 第八阶段续项 S63–S75（2026-11-30）

- R01 和 D01 原样归档。搜索及取页适配已解耦。实现公开 TTL 缓存、独立搜索会话、分级证据、严格引用编号，以及与模型相分离的网络费用账本。
- 经批准实测同一账号可用独立 Search 和 Fetch。完成同题 A/B/C 对照及官方报价定向复测，记录了缺少组合兼容性直接证据和媒体来源误选。
- SQLite v9 合成迁移和一致性回滚已验证。正式微信后台仍为 856e0d1，正式库仍为 v8。待作者审查后另行安排上线及真人验收。 [验收](docs/web-search-validation.md)

### D01 收尾 S76–S77（2026-11-30）

- 将 VERA 角色配置提升至 v4。使用本机私有剧情库只读验证 v3、v4 与显式回滚；用合成进度核对权限、记忆及剧情来源。
- 分开保存 30 分钟短期联网对话和可归档聊天，补齐过期、重启及撤回。无有效引用时明确说明无法核实。新搜索失败也会清除不相关的旧主题。
- 核对 main 为 deaa0ae，正式后台为 856e0d1、SQLite v8。候选完成迁移及备份恢复演练，待合并、费用及生产部署批准。 [发布准备](docs/validation/D01-release-readiness.md)

### D01 正式发布（2026-11-30）

- 运行提交 551a6c6 已快进合入 main。SQLite v8 完成一致性备份及 v9 升级，32 张原表逐行一致，VERA v4 加载通过，三个绑定和既有权限保留。
- LaunchAgent 正式启用 REST、本地网页读取及已批准费用控制。首次连接和重启后的三账号连接均验证通过。已转入真人验收与反馈收集。 [发布记录](docs/validation/D01-release-readiness.md)

### VERA v5 表达候选（2026-11-30）

- 只更新沈见微运行配置。队友日常可自然亲近并有姐姐式关照，私人信任和浪漫关系保持慢热。原工作簿溯源保留，停用旧疏离描述的提示词引用。
- 完成 14 类场景提示词覆盖、小规模 DeepSeek 试聊及 v4→v5→v4 隔离验证。 [变更与验收](docs/validation/VERA-v5-expression.md)

### VERA V5 社交表达补充（2026-11-30）

- 加强对反话、委屈、亲近和明确拒绝的判断。沈见微可以自然表达关照、拒绝偏袒、指出问题和修复自己造成的误会。
- 配置继续使用 V5，只更新沈见微的公开运行配置和样例。记录 V4/V5 真实 DeepSeek 对照、定向复测及尚待真人体验的范围。 [变更与验收](docs/validation/VERA-v5-expression.md)
- 已直接上线角色配置提交 `7827a51`，三个微信账号重连成功。通用程序继续运行 `551a6c6`，沿用 SQLite v9。

### VERA V6 角色扮演布局（2026-11-30）

- 支持配置式 Character、Relationship、Scenario、Voice，以及近轮相关的多轮示例和末位角色提醒。保留 V5 配置快照和通用旧路径。长期记忆、私有剧情和联网沿用现有机制。
- 完成三组 DeepSeek 合成对照。最后两处文字修订完成离线请求验证。 [组装与对照记录](docs/validation/VERA-v6-roleplay.md)
- 正式运行提交 `498d9a6`，VERA v6 已随 LaunchAgent 加载，三个微信账号重连通过。生产 SQLite 继续使用 v9。

### TAFFY V1 公开语料工程（2026-12-01）

- 完成独立语料工具、来源授权状态、清洗与标注规则、数据划分及统计。64 个来源，23 条候选中纳入 21 条，包括 19 条官方文字和 2 条浏览器画面校对的主播字幕。
- 本机完成 Whisper Tiny、Small 和 Large-v3-turbo 控制对照。真实直播音频或可导出的字幕文件待取得，30 分钟真实口语对照和规模目标未验收。 [语料报告](docs/research/taffy/corpus-report.md)

### TAFFY V1 第二轮真实语料（2026-12-01）

- 经作者批准从 Hugging Face 下载并校验固定公开分片。取得一场周年直播的 1,857 条真实录音，累计 93 分 10.263 秒，对应 1,857 条发布者转写和 22,394 字。
- 本机 Small 加热词复转 32 分 08.336 秒，Turbo 复核其中 8 分 24.412 秒。保留双方 ASR 原始结果、7 组带触发事件的语境指针、独立开发集统计和原有留出集。现有人工听校口语为 0 条，语体分离、第二场及独立口语评估待核实。
- 同场时间窗、候选版本选择、ASR 与媒体配对、合成标记继承及开发集导出通过回归。 [第二轮报告](docs/research/taffy/round-2.md)
- 作者补交 2021 年提问箱录播 P2。约 5 分 58 秒原片完成双模型离线转写，四处原画面与候选前后文绑定，整个原场预留给独立口语评估。 [提问箱入库](docs/research/taffy/qbox-2021-intake.md)
- 本机构建 TAFFY 语言分析包，保留 1,857 条发布者原字幕、22 段连续时间轴和 16 组语境。对 11 个重点真实音频窗口复转，另准备提问箱 P2 的局部复听素材。现有独立听校口语为 0 条，留出场次继续独立保存。

### TAFFY V1 第三方资源与语料补充（2026-12-01）

- 下载并校验 XzJosh 压缩包，安全解压 933 条 WAV，共 90 分 56.539 秒。完成全部片段本机 ASR，原场及形态待溯源，暂存独立私有区。
- 在同场周年语料上恢复 49 组 SC 文本对照，逐条复核 5 组引语及回应。公开视频实取四段，核读 24 条画面主播字幕。小菲语音盒登记 50 个标签，抽取 8 个音效供本机核对并独立保存。
- 比较同源两个开源项目及第三方产品公开证据。2021 留出不进入开发数据。 [补充资源报告](docs/research/taffy/supplement-resources.md)

### TAFFY V1 Hybrid 人格候选（2026-12-01）

- 基于 TAFFY 语料分支实现私有人格 `ace_taffy` v1，沿用 VERA V6 提示词布局和现有权限、分层记忆及工具。3 组固定多轮、20 组动态原创合成示例。全局 Story Director 开启时该人格仍不启用剧情。
- 筛查 47 个 SC 回复候选的 174 个片段，9 个窗口命中引语边界风险。仅借用 5 组文本交叉核读的结构。2021 年提问箱和未听校原句保持留出。
- 完成 8 场景 × 4 组真实 DeepSeek 合成盲测、全量回归和独立终端试聊。Hybrid 在承接短消息、接梗和场景联想有优势，间接询问身份和拒绝后的语气仍待真人验收。运行服务未切换。 [设计](docs/design/D03-taffy-v1-hybrid.md) · [验收](docs/validation/TAFFY-v1-hybrid.md)

### TAFFY V1 正式微信部署（2026-12-01）

- 统一 LaunchAgent 已切换至 `d76bc71`，三个账号完成 iLink 轮询。默认助手和 VERA v6 正常加载，生产 SQLite 保持 v9。
- 三个现有账号均可选择 TAFFY，保留此前人格选择。真实微信角色表现待用户试聊。 [部署与回滚](docs/validation/TAFFY-v1-hybrid.md#正式部署与授权2026-12-01)

### 微信单账号回复排查（2026-12-01）

- 安全重启后三个账号均连接，负责人账号的指令上行正常，手机回传仍异常，其他账号已由作者确认能收回复。诊断版记录了负责人请求的 HTTP 200、`ret=0` 和无服务端消息标识，保留原绑定和数据。 [故障实测](docs/validation/TAFFY-v1-hybrid.md#微信单账号回复故障2026-12-01)

### R04 / D04 普通 QQ 号第一阶段（2026-12-01）

- 重新核验 LLBot v9.0.8 / CLI v2.1.6 发布路径，静态下载并校验 Mac ARM64 归档。确认启动器 ad hoc 签名、随包启动脚本处理隔离属性、普通号 NTQQ 原生登录链仍待复核。
- 独立 OneBot 11 探针及模拟回归就绪，真实扫码和两位好友双向收发仍受组件和平台许可阻塞。正式适配器等待真人门槛。 [调研](docs/research/R04-qq-personal-account.md) · [设计](docs/design/D04-onebot-channel.md) · [验收](docs/validation/D04-qq-real-message.md)

### R04 / D04 普通 QQ 号运行条件复核（2026-12-01）

- 校验 LLBot Linux ARM64 与 NTQQ 发行件、Docker 脚本的实际部署边界和两种认证路径。Docker 环境实跑仅使用无网络官方基础镜像。两份 Yogurt ARM64 发行件及 Lagrange 构建矩阵完成静态复核。
- 账号许可及认证数据流的阻塞仍在，未运行普通号网关，真实手机验收 0/2。已形成官方机器人创建、添加、双好友私聊和重启验证计划。 [R04](docs/research/R04-qq-personal-account.md) · [官方机器人备选](docs/validation/D04-official-qq-sandbox.md)

### R04 普通号实测门槛复核（2026-12-01）

- 固定 LLBot ARM64 OCI 摘要，复核构建证明及 NTQQ 仓库预置原生文件与 npm 成品的逐文件一致性。确认发布流水线不编译这些原生件。
- 核验 Yogurt build 264 与 acidify 1.7.3 构建提交。断网容器实际运行至缺少签名服务时停止。平台许可、原生构建或签名服务证据仍阻塞普通号登录，两位好友手机实测 0/2。 [运行证据](docs/research/R04-qq-personal-account.md#第三轮--普通号实测的剩余条件)

### D05 统一 AI 后端 V2（2026-12-01）

- 从 `f9d294d` 创建 `codex/unified-core-v2`，实现 FastAPI Core、发送回执、独立 iLink / OneBot 11 渠道进程及跨平台身份关联设计。现有生产入口和数据库保持原有运行方式。
- 完成模拟双好友和双渠道端到端测试，以及本机 CLI 启动与 HTTP 冒烟。全量回归 235 项通过。
- 真实 QQ 继续保留 `codex/qq-onebot-v1`，LLBot 9.0.8 已在隔离 Docker Linux ARM64 实际启动。作者完成第三方 Auth Token 校验和小号扫码后再执行双好友手机验收。 [当前验收记录](docs/validation/D05-unified-core-v2.md)

### D06 普通 QQ 备用路线（2026-12-01）

- 跨平台身份关联、聊天历史共享及记忆合并暂缓。Core API 和 OneBot Adapter 继续使用现有实现。
- 三条候选路线并行核查。OpenQQ 实际 ARM64 构建遇到空 Dockerfile。Waylay 固定版源码可用于 ARM64 验证，已复现重启时的入站编号复用。Mac 官方 QQ 签名通过，新增只读 Accessibility 结构探针，目前等待在隔离会话登录测试号并授权。
- LLBot Auth Token 已申请。普通 QQ 双好友手机收发仍待真人验证。 [路线及实测记录](docs/validation/D06-qq-alternate-routes.md)

### LLBot 普通测试小号登录（2026-12-01）

- 修复隔离 ARM64 容器的原生模块加载问题。作者以已签发的 Auth Token 通过校验并正常扫码。WebUI 和本机 OneBot 均确认在线，手机收发等待指定两位好友。 [真人验收记录](docs/validation/D04-qq-real-message.md#llbot-测试小号真实登录)

### QQ 双好友真实手机验收（2026-12-01）

- 准备两位已同意测试的好友，正常使用独立普通 QQ 小号。两位各自手机发送测试口令并确认收到对应回复，实测 2/2。 [真人验收记录](docs/validation/D04-qq-real-message.md#双好友真实手机收发)
- 使用现有 OneBot Adapter 将真实网关接入独立 V2 实例，验证两位好友的状态命令、独立用户作用域和 SQLite 完整性。完成后停止试验实例，生产 iLink 继续运行。 [真实 V2 验收](docs/validation/D05-unified-core-v2.md#真实-qq-与隔离-v2-实例)

### QQ 真人 AI 验收准备与权限验证（2026-12-01）

- 独立 V2 以真实 LLBot 启动并加载 Default v1、VERA v6、TAFFY v1。通过手机配置管理员、批准普通用户、验证双方的隐私同意和两个人格的访问授权。
- 作者要求停止剩余验收。真实模型对话、记忆、工具、联网和重启恢复未执行，模型与联网调用均为 0。临时实例已停止，LLBot 和微信仍运行。 [验收记录](docs/validation/D05-qq-live-ai.md)

### D07–D10 集中开发候选（2026-12-01）

- 复核七项消息问题并保存基线证据。iLink 暂时故障自动恢复；V2 SQLite 增加 Inbox、批次、出站状态与回执，UNKNOWN 禁止自动发送。
- 独立 QQ 的 v9 快照已完成 v10 迁移与 v9 恢复，保留两用户和四条人格授权，外键完整。提供三份 LaunchAgent 候选生成及管理、Linux 配置和 QQ 集中手机清单。
- 同源管理台评审边界获批准。现有实现支持独立管理会话、脱敏用户与人格操作、事务前确认、待发任务状态、费用估算和审计。
- 当前开发候选的真实 DeepSeek、双手机完整 AI 聊天、真实重启和生产切换待集中验收。 [候选审查](docs/validation/D07-D10-release-review.md)

### QQ 独立后台试运行（2026-12-02）

- 固定运行 `0d815d1`，在独立 SQLite v10 和两个 macOS LaunchAgent 上上线 QQ 试运行。保存 v9 一致性备份。两个服务的异常退出恢复已实测。
- 带鉴权 OneBot 及本机 Web 管理台已在线。确认仅有一个 QQ Adapter。模型每日 24 次及 0.10 美元，关闭联网费用。保留微信生产。
- TAFFY 已有 3 次真实模型请求和持久化会话记录。双手机及 Default、VERA、记忆和工具的当前人工清单待回报。 [部署与回滚记录](docs/validation/D09-qq-pilot-deployment.md)

### D11 对话引擎隔离实验（2026-12-02）

- 新建 `codex/dialogue-engine-v3`，归档 R11 原文，建立合成数据、基线请求捕获、角色转换、上游验证与盲评工具。
- MaiBot 两角色完成原生 Planner 和 Replyer 离线链路。SillyTavern 两张卡与冻结历史进入原生请求。SparkCore 原生策略 12 例，固定 Gemini 与同模型方案冲突；实验 Supabase 已停止。
- 付费模型与人工盲评未执行，正式引擎尚未选定。 [D11 实验结果](docs/validation/D11-conversation-engine.md)

### D11 第二轮真实模型对照（2026-12-02）

- 实验模型出口、现金台账、VERA 全卡隔离、冻结历史、原生 MaiBot 表达及 SillyTavern 服务端已验证。SparkCore Strategy Hybrid 单独标记。
- 12 个案例四组主对照产生 44 条可盲评回复和 4 条失败。额外 12 次定向消融已执行。总计 72 次 DeepSeek，供应商实报 115,946 输入 Token 和 3,729 输出 Token，估算 0.017848 美元。
- MaiBot 完整分段使用原付费响应完成交付复核，原始实验和重放证据分开保留。当前待人工盲评及独立留出，未进入 S120–S127。 [验收报告](docs/validation/D11-dialogue-round2.md)

### D11 第三轮人工盲评及接入准备（2026-12-02）

- 12 题单选盲评已完成。对 Legacy 的明确胜负，SillyTavern 为 4 胜 3 负，MaiBot 为 3 胜 3 负，另各有 2 平。SillyTavern 在 VERA 为 3 胜 1 负，在 TAFFY 为 1 胜 2 负。六维和严重失误率缺少可评分数据。
- 保留 Legacy。SillyTavern 是优先的独立留出候选。真实留出、滚动长聊和最终选型待独立预算和审核。
- 修复 MaiBot 原生完成回执和请求指纹。新增冻结实验钱包、引擎契约、超时取消、按角色选择和后台回退候选。未改动 QQ 与微信运行环境。 [验收](docs/validation/D11-dialogue-round3.md)

### D11 第四轮双人格 SillyTavern 候选（2026-12-02）

- 原生 Prompt Manager、World Info、示例及 Author’s Note 已接入共享无界面运行时。管理设置、受控试用和回退持久化至 SQLite v11。
- 三组真实对照完成 88 次，费用估算 0.016896 美元。原生实际请求审查发现关系、口吻和示例展开缺陷，已修复并在实际原生模块离线复测。首批候选只作诊断。
- 综合评分 Excel 及导入功能已验证。修正候选等待补跑预算及正式人工评分。上线门槛继续分别适用于两个角色。 [实验结果](docs/validation/D11-dialogue-round4.md)

### D11 QQ 与微信直接上线（2026-12-02）

- 原生 SillyTavern 由独立回环 LaunchAgent 托管。QQ 和微信运行 `f7b6e9e`，两端 VERA v6 与 TAFFY v1 使用 SillyTavern，Default v1 使用 Legacy。
- QQ 平台在线，微信三个既有绑定确认轮询连接。QQ v10 与微信 v9 已分别通过一致性备份和逐表核对迁至各自 v11 副本。
- 作者要求暂停补测。此次没有额外付费实验和主动真人聊天。 [正式切换记录](docs/validation/D11-dual-channel-release.md)

### D12 TAFFY v2 原版 Skill 双渠道候选（2026-12-02）

- 固定上游 `ace-taffy@0.2.10`，完整归档指定原文件和摘要。TAFFY v2 共同使用主播与观众关系，旧版文件独立保留。
- 原生三组完成 24 条最终请求离线核对。新增共享运行时健康探测、熔断、预算裁剪、后台状态和双渠道隔离回归。
- 作者已批准发布。微信和 QQ 正式运行 `0abb6f3`，两端加载 TAFFY v2 与 Skill 0.2.10。QQ 鉴权在线，微信三个原 iLink 绑定均连通。两库各 41 张表与停服备份逐表一致。手机体验及真实模型对照待验证。 [正式发布记录](docs/validation/D12-dual-channel-release.md)

### D12 短句消息双端发布（2026-12-02）

- 微信与 QQ 同步运行 `3a7ab3e`。TAFFY 和 VERA 启用句子分片及异步发送节奏，Default 沿用原布局。管理台可修改两端共用的回复设置。
- QQ 网关及微信三个 iLink 绑定均连通，既有数据库与停服备份逐表一致。未主动发送真人测试消息。 [验收与回退](docs/validation/D12-sentence-delivery.md)

### D13 FastAPI 双渠道候选（2026-12-02）

- 一个 Core 为微信与 QQ 提供统一接口及管理台，两端 SQLite 独立。新增分片均衡、脱敏计量、QQ 已受理任务恢复、原微信游标续接和受控 Adapter 恢复。
- 两个生产 v11 的只读演练各 41 张旧表与候选相同，3 份绑定和游标已核对。旧运行程序成功打开回退副本。待作者批准正式切换和真人验收。 [迁移演练](docs/validation/D13-migration-rehearsal.md)
- 2026-12-07：W5-P 生产上线 0acc0542：写作 Skill 1.1.0，管理台可选 Kimi 中国区/Mistral Large 4；5 元预算、自动关闭、投递开启；iLink online，QQ 因 LLBot 登录签名失效 offline；未生成/发送。
- 2026-12-07：W8 接管 core 3b88cdb，创建 dsh/vera-w8-release；W806 素材模式/提炼/费用 UI 完成；独立 DeepSeek Key 缺失，真实三模式盲评 0 请求/¥0，未生成作品；未部署。
- 2026-12-07：W8 三模式真实盲评完成：5 次物理请求（含1次失败Chat），成功批次 ¥0.336933；Chat/Memory/Literary 三篇匿名作品待用户评分；W806 UI、runner、候选、报告已提交；未部署。
- 2026-12-07：W9 CP 同人 A/B/C 候选与 Skill 1.5.0 完成；复用 W8 文学包，静态预检总额 885,545 microCNY；真实请求 0，待批准 ¥1.20/3次；未上线。
- 2026-12-08：W9 A/B/C 真实完成，实际 344,606 microCNY；三篇匿名作品待评分；Skill 1.5.0 未上线。
