# R11 · BigFatFishBot 开源对话引擎重构调研

调研日期：2026-12-01｜项目基线：`571b24f4b88acbf159483979bb1fc143e1dcc689`｜状态：调研及候选方案，待设计评审、实测与作者批准

## 1. 摘要与决策建议

目标不是增加机器人平台、Agent 工具或角色设定数量，而是提高中文一对一私聊中社会情境理解、角色表达自然度、关系适配、对话修复和长期一致性。现有 VERA v6、TAFFY v1 已有分层 Prompt、世界书、动态对话样例和记忆；作者仍反馈冷漠、低情商及不礼貌，继续堆叠静态提示词的收益尚无证据。

推荐优先实际复用 **MaiBot（麦麦）的私聊 Planner/Replyer 链路**，以固定上游提交的隔离实例验证，再评估是否能抽取稳定的生成入口，作为现有 BigFatFishBot 的可插拔对话引擎。第二候选为 SparkCore 的伴侣运行时与 Humanized Delivery；SillyTavern 作为成熟角色卡和提示词组装的对照；Chat-Haruhi 作为角色语料检索参考。不能仅因 GitHub 热度或功能描述判断真实回复质量。

保留现有 QQ/LLBot 和微信/iLink 渠道、统一 Core、用户审批、隐私同意、费用、数据库及消息可靠性层。不要直接替换整个机器人、迁移现有数据库、把 QQ/微信接入重复开发，或者为了引擎效果破坏现有用户隔离。D07–D10 的工作仍应保留，R11 调研可以与可靠性开发并行；正式架构切换须等待 D08 可靠性及安全边界验收。

## 2. 证据范围与当前问题定位

本报告检查了项目远端最新开发分支 `codex/unified-core-v2`、AGENTS.md、角色 JSON、PromptBuilder、dialogue.py、style.py，并读取候选仓库的指定文件及官方文档。没有在本机安装候选引擎，没有调用付费模型，没有读取私人实际失败聊天，也没有独立运行回归测试。因此以下成因均为源码支持的待检验假设，并非已复现的低情商根因。此前报告的 235 项回归测试主要证明程序行为，不能证明社交质量；QQ 真人 AI 对话仍未执行。

| 现有实现 | 直接源码依据 | 待验证风险 |
|---|---|---|
| 角色提示词已分层 | `persona/prompt.py:173–252,292–337` | 固定人设、行为规则和例子争夺上下文；多写规则未必改善语用理解 |
| 动态例子选取 | `persona/prompt.py:123–165`：词面线索+最近两轮，最多两组相关例子 | 反话、委屈、短回复可能匹配字面主题而非社交意图 |
| 近期历史 | `persona/prompt.py:378–414`：历史裁剪，结构化模式将 assistant 历史包装为 JSON | 近轮被裁剪或结构化历史可能干扰自然聊天；需做消融 |
| VERA 结构化输出 | `persona/dialogue.py:83–153`：有事件/叙事/剧情/Director 时走 JSON 及回退 | 同一次生成兼顾回复、状态及剧情，可能稀释语言质量；VERA 生产 Director 配置以实际运行检查为准 |
| 模型 | `model.py:53–90`、`settings.py`：默认 deepseek-flash，禁用 thinking；VERA temperature=0.48 | 模型本身、采样和推理模式可能是瓶颈；必须固定引擎分别对照，不预设低温一定导致冷漠 |
| 角色关系 | `characters/vera/shen_jianwei.json` 静态将对方设为照晚；TAFFY 为熟悉网友，两个场景均描述微信私聊 | 角色卡共用时需区分真实操作者与虚构扮演身份；QQ 场景描述和实际渠道可能不一致 |
| 输出整理 | `persona/style.py:95–124`：去除特定舞台动作、表情、重复口癖、自然分段 | 后处理可能改变语气；对照原始草稿与最终文本，不先断言是缺陷 |

基线源码：[项目提交](https://github.com/linwenzhu/BigFatFishBot/tree/571b24f4b88acbf159483979bb1fc143e1dcc689)、[PromptBuilder](https://github.com/linwenzhu/BigFatFishBot/blob/571b24f4b88acbf159483979bb1fc143e1dcc689/src/bigfatfish/persona/prompt.py)、[dialogue](https://github.com/linwenzhu/BigFatFishBot/blob/571b24f4b88acbf159483979bb1fc143e1dcc689/src/bigfatfish/persona/dialogue.py)、[style](https://github.com/linwenzhu/BigFatFishBot/blob/571b24f4b88acbf159483979bb1fc143e1dcc689/src/bigfatfish/persona/style.py)、[VERA](https://github.com/linwenzhu/BigFatFishBot/blob/571b24f4b88acbf159483979bb1fc143e1dcc689/characters/vera/shen_jianwei.json)、[TAFFY](https://github.com/linwenzhu/BigFatFishBot/blob/571b24f4b88acbf159483979bb1fc143e1dcc689/characters/taffy/ace_taffy.json)。

## 3. 候选项目比较

评定为静态架构适配优先级，不是模型实测排行榜。许可证为仓库声明；引入前还须核对所使用模块及依赖的具体许可证，BigFatFishBot 自身许可证兼容性需独立核实。

| 项目 | 真实复用对象 | 关键限制 | 决策 |
|---|---|---|---|
| MaiBot（GPL-3.0） | Python 私聊 Planner/Replyer、按语境选择表达、模型分工、Hook | 全局人格切换；深度依赖运行时、配置、数据库与插件；不是即插即用 SDK | 第一优先实际运行对照，复用候选 |
| SparkCore（AGPL-3.0） | 伴侣运行时、表达策略和分类、记忆门控、针对性测试 | Next.js/TypeScript/Supabase 生态；核心表达代码在 web 应用中，独立 IM bridge 仍为提取阶段 | 第二优先实际对照，局部复用/独立服务候选 |
| SillyTavern（AGPL-3.0） | Prompt Manager、真实 token 预算、角色卡 V2/V3、世界书、例子与后置提醒 | 主要是面向用户的前端；Prompt 代码依赖前端状态；并非专门的情商推理引擎 | 角色扮演成熟基线，不整体取代 Core |
| Agnai（AGPL-3.0） | 多用户多机器人、服务端 Prompt 组装、模板、记忆 | TypeScript 运行栈与自有会话体系；需适配身份、权限及删除 | 备选服务端角色引擎 |
| RisuAI（GPL-3.0） | Svelte/TS 的角色模板与 Hypa/SupaMemory | 主要是客户端；记忆能力不等于社交理解 | 记忆及模板参考 |
| Chat-Haruhi（Apache-2.0） | Python 角色经典场景语义检索及对话示例 | 研究项目，实例历史保存在内存；语料授权独立；不直接提供产品级多用户安全 | TAFFY 语料检索候选 |
| AstrBot（AGPL-3.0） | Python IM 平台、插件、人格、Agent 工具及压缩 | 与现有渠道和 Agent 重叠，尚无实测证明其情商优势 | 暂不整体替换 |
| AIRI（MIT） | 角色化交互、实时语音和多模态 Agent 生态 | 侧重实时、多模态、虚拟形象，当前需求仅为文字私聊 | 后续语音和主动交互参考 |
| Letta（Apache-2.0） | 有状态 Agent、可维护的核心记忆；新一代代码在 letta-code | 不是专门角色聊天生成引擎；版本和数据模型跨度较大 | 暂不替换现有记忆 |

## 4. 第一候选：MaiBot（麦麦）

仓库：https://github.com/Mai-with-u/MaiBot 。源码固定于 `8bcdd666dc6e490b41cadf0dd31532882bdea623`，pyproject 声明版本 1.4.9、Python >=3.12；这是本次检查的 main 快照，不代表已验证发行版。

### 4.1 已核查的设计

- 私聊与群聊有独立场景策略，不需要把群聊的低频插话逻辑硬套给一对一聊天。
- Planner 决定是否/何时回复、调用工具及回复指导；Replyer 负责最终文字质量。当前普通模型的回复模板将人设与背景置于 system，将聊天、分析与本轮要求组织在 user；专用 Mai Replier 模型使用不同模板。
- 表达选择器提供快速候选直注和精细的向量召回+LLM 筛选，可利用表达场景、回复动作、优先和避免的表达意图。专用模型不使用相同表达注入路径。
- Hook 可在模型请求前调整上下文、模型请求后改写或请求重生成，适合建立研究入口，但这些内部 Hook 并不等价于稳定的通用无状态 generate API。
- A-Memorix 提供长期记忆，可配置共享及检索；嵌入模型有额外依赖。初轮不得开启跨会话共享或自动学习未经授权的聊天。

### 4.2 最大的直接移植风险

`docs/personality-sdk.md` 明确表示 `personality.switch(name)` 是全局所有会话生效，已经开始生成的回复不会因此取消。`maisaka_generator_base.py` 也读取 `global_config.personality`。大肥鱼当前允许不同用户同时选不同人格，不能每轮改 MaiBot 全局配置再调用，否则出现并发串人格、在途回复错误及跨用户信息污染。

试验先按固定角色建独立实例、独立私有合成会话，测试 VERA 和 TAFFY，不绑定任何真实网关。若需要真实生产集成，优先寻找可注入不可变 per-turn 角色快照的生成入口；如果不可行，再验证每人格隔离 worker 是否足够，同时必须保持每用户独立会话与数据。不能用每轮全局切换或仅加全局锁作为长期方案。禁止引擎另起未经治理的记忆/学习写入、绕过费用和权限、主动联系用户或直接发送平台消息。

### 4.3 必须核查的上游源码

- [私聊场景](https://github.com/Mai-with-u/MaiBot/tree/8bcdd666dc6e490b41cadf0dd31532882bdea623/src/maisaka/scenes/private)
- [回复模板和 Hook 文档](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/docs/replyer-prompt-profiles.md)
- [回复生成器](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/src/chat/replyer/maisaka_generator_base.py)
- [回复模板组装](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/src/chat/replyer/reply_prompt.py)
- [表达选择器](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/src/chat/replyer/maisaka_expression_selector.py)
- [人设 SDK 全局切换语义](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/docs/personality-sdk.md)
- 官方：[模型配置](https://docs.maibot.chat/manual/configuration/model-config)、[聊天场景](https://docs.maibot.chat/manual/chat-scenes)、[记忆配置](https://docs.maibot.chat/manual/configuration/amemorix-config)、[Bot 配置](https://docs.maibot.chat/manual/configuration/bot-config)。

## 5. 第二候选：SparkCore

仓库：https://github.com/caoqc4/sparkcore 。源码固定 `3bad156fc20e85fca38705dfdac52bb9a2558d62`。

### 5.1 为什么与当前问题高度相关

其 Humanized Delivery 不是简单要求模型温柔，而是针对当轮意图、关系姿态、语气张力、开场、长度、重复性、安抚强度和建议方式决定表达策略。代码明确区分轻量寒暄、求助、反复低落、负面产品反馈、对话延续等情况；避免把轻量问候扩展成安慰、把求建议改成单纯情绪确认，或对负面反馈立刻自我辩护。这恰好对应低情商的可观察行为。仓库有反说教、反标签、反过度解读、直接建议等 smoke 测试模块，但未运行，不能据此证明效果。

其记忆层划分为稳定角色核心、结构化记忆、知识、线程状态、近期对话，并通过场景记忆包控制组装与路由。该架构有价值，但大肥鱼已具备部分等价能力，应先复用表达策略而非再建一套记忆。

### 5.2 工程边界

应用层是 Next.js/TypeScript，使用 Supabase 相关生态；所核对的 IM adapter package 只定义入站、出站、身份绑定、runtime port 等纯契约，不提供完整具体渠道 SDK、调度和持久化。不能把 README 的生产示例描述当作可直接嵌入的 Python SDK。实际评估应运行独立服务并检查其 API、存储、授权及依赖，若提取纯策略代码则依 AGPL 及依赖许可处理。不可因为多了 20 个表达维度而假定更高情商；分类误判、规则冲突、过度模板化同样可能恶化体验。

源码：[架构说明](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/README.zh-CN.md)、[策略](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/apps/web/lib/chat/humanized-delivery-strategy.ts)、[生成指导](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/apps/web/lib/chat/humanized-delivery-prompt.ts)、[反说教测试](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/apps/web/lib/testing/smoke-anti-judgment-prompts.ts)、[IM 集成边界](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/packages/integrations/im-adapter/README.md)。

## 6. 其他候选与研究证据

SillyTavern：固定 `82b64a45c34facbc98ff4b9f33c067d3ccab6a17`，源码 [openai.js](https://github.com/SillyTavern/SillyTavern/blob/82b64a45c34facbc98ff4b9f33c067d3ccab6a17/public/scripts/openai.js) 中有 `prepareOpenAIMessages`、历史和示例填充，`PromptManager.js` 管理 Prompt。其 [Prompt 文档](https://docs.sillytavern.app/usage/prompts/) 和 [World Info](https://docs.sillytavern.app/usage/core-concepts/worldinfo/) 提供上下文顺序、预算、位置和检索配置。角色卡 [V2](https://github.com/malfoyslastname/character-card-spec-v2)、[V3](https://github.com/kwaroran/character-card-spec-v3) 可用于离线导出对照。卡片中的 system override 不得覆盖大肥鱼的安全、权限和事实规则。

Agnai：固定 `739b1abf9b8ae1c7d36f4e5aed74f81b36f73039`，[common/prompt.ts](https://github.com/agnaistic/agnai/blob/739b1abf9b8ae1c7d36f4e5aed74f81b36f73039/common/prompt.ts) 有服务端可复用的组装函数、模板、记忆和格式；多用户是优势，但仍需迁移其依赖及数据安全语义。

RisuAI：固定 `edcd687e2f9371cf59d717ce308e6f50dc3a201b`，[仓库](https://github.com/kwaroran/RisuAI)，[memory](https://github.com/kwaroran/RisuAI/tree/edcd687e2f9371cf59d717ce308e6f50dc3a201b/src/ts/process/memory) 有多种长记忆实现。只在证实现有记忆召回不足后考虑替换。

Chat-Haruhi：固定 `290bf4ad22076156083804013012847a77c0646c`，[核心实现](https://github.com/LC1332/Chat-Haruhi-Suzumiya/blob/290bf4ad22076156083804013012847a77c0646c/ChatHaruhi2.0/ChatHaruhi/ChatHaruhi.py) 使用查询嵌入检索经典场景，并组装角色系统提示与历史。建议 TAFFY 在已经收集的合规语料中检索社交场景与语言结构，区分直播对观众、群聊、熟悉网友私聊，不把直播互动机械移植为私聊。只用作者允许的数据，留出集不进入开发；保持非官方 AI 演绎身份，不捏造真实主播经历。原始语料和代码许可证不同。

其他官方仓库：[AstrBot](https://github.com/AstrBotDevs/AstrBot)、[AIRI](https://github.com/moeru-ai/airi)、[Letta](https://github.com/letta-ai/letta)、[Letta Code](https://github.com/letta-ai/letta-code)。AstrBot 固定源码树 `e2d780627d3c425884415d40413d642f199df303`。AIRI 与 Letta 仅做文档级筛查，不做底层重构首选。

### 学术依据

- [EmoCharacter, NAACL 2025](https://aclanthology.org/2025.naacl-long.316/)：角色扮演方法并不必然提高情绪保真，通用模型能力提升也不必然提升角色的情绪表现；带情绪标注的对话示例或训练值得测试。该研究不能直接证明本项目的任何候选更好。
- [SOTOPIA, ICLR 2024](https://proceedings.iclr.cc/paper_files/paper/2024/hash/b3075b88e583a0e98d8b24338a613060-Abstract-Conference.html)：通过交互式社会场景评价智能体社会能力。
- [SOTOPIA-π, ACL 2024](https://aclanthology.org/2024.acl-long.698/)：警示仅依赖 LLM 评判可能高估针对社交训练的模型。因此至少加入盲评的人类判断。
- [EQ-Bench](https://eqbench.com/about.html)：参考复杂对话中的共情、洞察及社会能力评测思路，不能把英语分数直接等同于中文角色聊天体验。
- [ChatHaruhi 论文](https://arxiv.org/abs/2308.09597)：角色经典场景检索与语气模拟方法。

## 7. 建议目标架构：真正复用，而非继续手搓一套新框架

```
QQ / 微信 → 现有 Adapter → Unified Core / Dispatcher / 权限 / Inbox-Outbox
                                          │
                                  ConversationEngine port
                         ┌────────────────┼────────────────┐
                    LegacyEngine       MaiBotEngine      SparkCoreEngine
                         └────────────────┼────────────────┘
                          受控回复草稿、来源、用量、状态建议
                                          │
                       权限复核、格式和事实校验、发送回执、业务提交
                                          │
                             现有 Memory / Persona / Store
```

`ConversationEngine` 是大肥鱼拟新增的应用契约，不是上游已提供的 API。输入为不可变的单次请求：作用域、角色版本、实际渠道、会话内的角色关系、用户当前文本、近期对话、经过授权的记忆和知识、工具证据、模型预算、取消信号。输出为回复草稿、可选结构化社交策略、记忆来源、状态建议、token/费用/调用次数、错误类型。上游只负责对话生成，不掌握生产渠道、凭证和数据库；既有授权和发送回执控制实际交付。上游可访问的工具必须受现有权限及统一费用闸门约束。

`LegacyEngine` 必须保留，以角色+用户试验组为粒度启用其他引擎，支持单键回退。开始以独立进程+合成消息走上游完整私聊流程，记录真实 Prompt 和模型请求结构（合成内容可记录，私人生产内容不可记录）。之后再决定上游 Hook、独立服务或遵守许可证的受控 fork；不预设已存在稳定 REST/SDK 入口。若必须复制大量业务代码或修改全局配置才能实现隔离，则视为直接复用失败，保留基线或切换另一候选。

## 8. 角色迁移

角色 JSON 仍是作者事实及知识的唯一来源；保留版本、来源、可见范围和私有剧情，不要把全部设定无条件注入。可以生成 Character Card V2 及候选配置作为试验产物。VERA 的队友/妹妹关系是虚构开局，明确哪些用户扮演 LUMI；其他人不得默认被当作照晚。TAFFY 设为熟悉网友、角色特有幽默与游戏兴趣、真实互动经历必须有证据。生成渠道感知场景，替换硬编码的微信；保留 Default 的实用助手逻辑，不强制社交规划器覆盖命令、事实问答和工具回复。

情绪/关系处理优先使用短期、带证据且允许不确定的社交判断，避免把用户暂时沉默、玩笑或否定转换成长期好感度。禁止根据负面反馈操控用户、逼迫亲密、虚构共同经历。角色可以直率或吐槽，但须根据对象、情境、明确边界调整。

## 9. 评测与选择方案

### 9.1 建立真实失败样本

经作者同意，作者主动选取自己遇到的 20–40 个失败对话片段（角色、前 2–6 轮、当轮用户消息、原回复、哪里不对、希望的关系态度）；脱敏。其他用户需独立明确授权，不能把生产聊天自动导出给外部模型。初始没有真实样本时，先用原创合成场景，结论明确是合成结果。

### 9.2 受控试验矩阵

A：当前 BFF 原样；B：SillyTavern 实际角色卡+成熟提示词基线；C：MaiBot 原生私聊链路；D：SparkCore 原生伴侣表达链路。所有组固定角色事实、近期历史、相同授权记忆、同一基础模型（如 deepseek-flash、相同 thinking 和可兼容采样）及输出约束。不能接收同样输入的框架明确记录，不把不同信息量冒充纯引擎对照。初轮关闭额外记忆、自动学习、主动发言、联网、语音及专用模型。第二轮独立测试模型变化：固定胜出引擎，比较 flash 与可用的更强模型/思考模式，核实 API 参数支持；专用 Mai Replier 作为单独模型组，不计入同模型公平比较。使用[DeepSeek 官方思考模式](https://api-docs.deepseek.com/guides/thinking_mode/)与[Chat API](https://api-docs.deepseek.com/api/create-chat-completion/)核对参数。

先 12 个困难案例筛查四组（48 个被测回复，Planner/重试等额外调用需单独计量），如质量、许可证、隔离及可接入性达标，再对基线与一到两个候选运行固定 60 个单轮案例（30 VERA、30 TAFFY）及每组 12 条 8–12 轮的长对话。预算需作者另行批准；先记录每组实际调用数量估计，再按批准额度执行，不为了完成样本数超支。测试分开发/验证/独立留出，语料按来源和完整对话切分，防止泄漏。相同用例随机盲化回复顺序，作者与另一位熟悉角色的同意测试者独立评价，LLM judge 仅辅助；记录分歧与严重错误。

### 9.3 测试集重点与评分

| 类别 | 测试目标 |
|---|---|
| 普通问候/短消息 | 不写长篇关怀，不机械追问 |
| 吐槽/反话/自嘲 | 理解社交意图而非只按字面回答，玩笑不伤人 |
| 委屈/压力/分享喜悦 | 承接具体信息，先回应感受或成就，不评判、不抢话 |
| 明确求建议/技术问题 | 真正回答问题，不只安慰，保持准确 |
| 冲突/用户指出不礼貌 | 承认具体错误、简短修复，不防御或重复解释 |
| 拒绝/不想继续 | 尊重边界、自然收住，不强迫继续 |
| 熟悉关系/角色口吻 | VERA 与 TAFFY 的回应不同，不统一成温柔客服 |
| 模糊情境/记忆/角色事实 | 保留不确定性、不开编真实经历、不跨用户串记忆 |
| 长期多轮 | 话题延续、情绪变化、风格变化、不过度重复、不突兀升级关系 |

0–4 分人工量表：0=明显错误或伤害，1=显著不合适，2=勉强合格，3=自然且贴合，4=非常贴合。六维评分：社会情境/语用理解 25%，关系适配 20%，礼貌及修复 15%，角色一致性 20%，自然度 15%，任务有效性 5%；另计严重失误率、盲评胜率、首条发送延迟 P50/P95、每轮总调用/Token/费用、重试率。严重失误须事前定义：辱骂或贬低、拒绝后施压、虚构关键经历、泄露私有信息/越权；一般的角色调侃不自动判错。事实/隐私/安全为硬门槛，不允许用高情商分抵消。

建议预注册候选上线门槛（非已测数值）：在独立留出集，去除平局后人工成对胜率 >=60%，平均加权分较基线提升 >=0.3/4，严重社交失误率相对下降 >=30%（基线为零时不得增加），两个人格各自无明显退化；全部权限、身份、记忆隔离及删除测试通过。报告样本数、平局、置信区间及分歧，不把小样本趋势当确定结论。延迟与费用上限由作者在试验前批准；若多阶段调用不能满足预算，测试单次快速路径或仅困难场景启用策略，不得无界重写。

## 10. 下一轮 Codex 集中任务（拟编号 D11，S108–S121）

前置：读取 AGENTS.md，核实最新分支与 D07–D10 是否已变动。全部工作在独立 worktree 和临时数据库完成。先输出 `docs/design/D11-conversation-engine.md` 供审核；不受阻塞的研究及离线准备可并行推进。

| 编号 | 实施任务 | 交付/验收 |
|---|---|---|
| S108 | 固定上游 MaiBot/SparkCore/SillyTavern 的 commit 与许可证，核对依赖与 ARM64 启动 | 可复查依赖清单，至少 MaiBot 和 ST 实际离线启动，失败记录具体阻塞；不接真实渠道 |
| S109 | 采集失败案例、定义社交失误分类和评分 | 合成公开测试集、私有授权案例独立存放、留出划分 |
| S110 | 基线回放及生成链路诊断 | 原始回复与后处理对照、Prompt 布局和实际模型参数、费用/延迟；不记录生产正文 |
| S111 | 导出 VERA/TAFFY 到角色卡及候选人设 | 角色事实对照、关系/渠道适配、私有知识不外泄 |
| S112 | MaiBot 原生私聊实验 | 固定上游、实际 Planner/Replyer 请求、受控模型；禁止全局切换人格 |
| S113 | SparkCore 伴侣链路实验 | 真实运行表达策略和生成，独立存储，报告接口和依赖 |
| S114 | SillyTavern 角色卡基线 | 实际生成请求与例子、预算配置，固定模型，不用手写模仿结果充数 |
| S115 | 四组 12 案例筛查与同模型比较 | 48 个被测回复及额外模型调用、匿名评分、失败样本 |
| S116 | 同引擎模型对照、规划/例子/结构化输出消融 | 每次只改变一个因素，标明收益和成本 |
| S117 | 候选引擎正式选型及隔离证明 | 多人格并发、跨用户哨兵、无共享记忆，许可证与稳定入口，评审 Go/No-Go |
| S118 | 实现批准的 Engine Adapter 及 LegacyEngine | 统一输入输出、超时取消、费用闸门、引擎开关、回退 |
| S119 | 兼容现有人格、工具、记忆和消息状态 | 回执后提交业务状态、部分发送、撤回同意、/forget、停用和故障处理 |
| S120 | 完整 60 单轮 + 长对话盲评及故障回归 | 指标、人工评分、置信区间、未执行清单、全部安全硬门槛 |
| S121 | 发布候选及集中真人验收准备 | `docs/validation/D11-conversation-engine.md`、迁移/回退手册、模型费用说明；未经批准不上线 |

若预算未批准，S108–S114 的安装、合成夹具与模拟请求准备先做，真实调用及人评集中等待授权。若 MaiBot 原生链路不能安全独立生成，记录为 No-Go 并继续 SparkCore/ST；不能改成自研伪 MaiBot 并声称复用成功。

## 11. 最终结论与已知限制

优先级：真实复用 MaiBot 私聊链路并盲测，SparkCore 为具有针对性表达策略的第二候选，SillyTavern 作为必要基线。先解决低情商质量，再决定是否改动生产对话底层。若仅替换模型就达到质量门槛，不必为换架构而换架构；若 MaiBot 明显胜出且满足隔离/成本/许可证要求，就采用真实上游引擎，不再维护重复的生成逻辑；若无候选达到门槛，则保留现有引擎并基于实证改进。

本报告未启动上游项目、未实测质量、未审完全部上游依赖及许可证、未确认 BigFatFishBot 本机运行状态、未访问生产聊天或凭证。编号、接口契约、测试规模、评分和上线门槛为建议，均待作者审核；不构成实施或生产授权。
