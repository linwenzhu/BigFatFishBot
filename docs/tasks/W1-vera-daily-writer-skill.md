# W1 — VERA Daily Writer：文学创作 Skill 与单次生成质量验证

执行者：Codex。审稿/签核：ChatGPT + 用户。仓库 linwenzhu/BigFatFishBot，开发分支 codex/vera-daily-writer-w1，基线 df95281b2f59113c47cc0a55fb55a1abc3044be6。
本分支与 D16 发布线隔离。本轮仅验证文学创作质量，不合并、不部署、不修改现有人格、不实现每日调度、自动发送、控制台或新数据库迁移。不得阻塞 D16。若发现现有运行时不支持所需能力，记录 W2 依赖，不能借机大规模重构。

## 0. 已确定的产品要求（不可自行改动）
- 未来产品每天读取当前用户与 VERA 的当天聊天记录，结合人物书及 VERA 合法可知的记忆/关系/剧情，写成一篇面向该用户的文学作品，并发送给该用户。
- **文章必须围绕当前用户及 VERA 与用户的关系或共同经历。** 用户是叙事核心，不是可有可无的灵感来源。禁止独立于用户的风景散文、无关小说或工作日报。可以表现不满、困惑、幽默、反思、普通相处，不强制爱情、赞美或煽情。
- 由模型在同一次生成中选择主题、体裁、标题、叙述视角、结构与虚构程度。半虚构为主，自由创作为辅；没有固定体裁分类器、比例或模板。日记、随笔、书信、内心独白、短篇小说、隐喻性故事仅供参考。
- 半虚构：实际聊天作为依据，可以创造 VERA 的合乎人物设定的想象、内心、环境及未发生的文学场景；不得冒充真实用户说过的话、经历、决定、感受或行为。自由创作：可以另设世界或场景，但主题和人物关系必须与当前用户相关，读者能识别其虚构性质。文章不进入正式剧情、聊天长期记忆或关系状态。
- 人物书约束高于写作规则。有限视角必须守住知情边界：只能使用 VERA 实际可知的世界信息和关系阶段，允许角色误解，不得使用隐藏剧情、其他用户或全知资料。不能因创作改变既定设定。
- 模型暂定现有 Kimi K3.1 Pro profile（先以实际配置和模型 ID 核实，历史报告为 kimi/kimi-k3.1-pro，不能将营销名当 API ID 或自动换模型）。每篇作品最多一次逻辑生成请求：程序完成读取、整理、上下文、校验、持久化；只在最终创作调用模型。禁止运行时 Agent/Pi/MCP/RAG 模型检索、模型摘要、体裁分类、评审、润色、重写或自动生成重试。模型内部推理不算另一次逻辑调用；供应商自动重试也须关闭或严格证明未发生额外请求。
- 本轮不承诺固定字数；默认中文正文建议500–1500字，素材少时可以更短，诗歌等体裁适用不同长度。无足够素材不强造事件。

## W101：上游 Skill 源码与许可复核
以下均为 ChatGPT 已通过 GitHub 核实的固定版本。Codex 必须读实际源码，不只读 README，不取可变 main 最新版覆盖固定来源。

### A. human-writing 1.2.0（MIT）
https://github.com/KKKKhazix/human-writing/tree/288297b6c2d9b6df23e0ceb64888443f15cfbcc3/human-writing
必读 human-writing/SKILL.md、references/fiction.md、reality.md、formats.md、forum-prose.md、revision.md、scripts/check_prose.py；另外核对 dist/human-writing-lite.md、根 LICENSE 和 human-writing/LICENSE。
提取自然中文、人物选择/动作/对白、有限视角、混合创作、素材充分性、具体细节、句子节奏及非机械结尾。不要移植论坛文章的固定说话姿态、商业新闻规则、强制多轮改稿。标点/禁词等规则作为适用文体的诊断，不凌驾人物声线与诗歌等特殊文体。check_prose.py 仅用于离线诊断；不得自动删改正文或再调用模型。

### B. novel_skill-CN 3.1.0（MIT，实际 Skill 名 novel-coauthor-zh）
https://github.com/AlexBybye/novel_skill-CN/tree/def84c209602163dc4dd5c092547464363145f0d
必读 SKILL.md、references/emotional-immersion.md、character-vitality.md、six-dimension-quality.md、lived-scenes.md、dialogue.md、narrative-variation.md、novel-humanizer.md、style.md、prose-exemplars.md；补充 character-design.md、dialogue-audience.md、dialogue-in-scene.md、memory.md、two-pass-workflow.md、README、LICENSE、UPSTREAM-LICENSE.txt、references/dialogue-only/LICENSE。
提取人物生命力、情绪与关系阶段相称、内外表达差异、私人诉求、人物不必正确或克制、真实心理活动、自然对白、感官环境、因果与跨作品变化。遵从新版 emotional-immersion 对一刀切留白/克制的修正。不要移植长篇章节管理、一稿一修多请求、角色模板替代 VERA、强制填写心理/外貌/环境清单、自动归档写回人物状态。原作小说引用与第三方材料不直接复制；只在许可明确时采用原创参考段落，优先自写例子。

### C. 其他候选仅作方法论参考
- Chinese-WebNovel-Skill v2 固定对象 96709f477f4b59be856ebb10bec052dd0452b846：character_consistency/dialogue/anti_ai_voice/transition/plot_logic/chapter_ending runtime 与 source_index；未核实明确许可，不复制源文件或原始语料。
- fiction-writing-prose：alt-code-ai/agent 8693ecd0e1e320f7063be13e6c2ec8dffac82f6b，skills/fiction-writing-prose/SKILL.md；不直接复制整份英文 Skill。
- Agent Chronicle d32df132469c7c29831f268cdc1bfa28911dfcf7：仅参考日记归档/关系连续性，不执行其 SkillBoss API、自动记忆写入或安装脚本；package.json MIT 声明但独立许可证未核实。
- junyi-skills a55af03e54250bdfcc19948bcc9258108da3bc01，junyi-content-distiller：只参考素材可追溯性，不运行多阶段蒸馏；CC BY-NC 4.0，若复用具体受许可内容遵守署名等条款。
- sun-style-writing 当前404，不纳入依赖、不使用未经验证的文件。
交付 docs/research/VERA-W1-skill-source-review.md：每项记录 repo/固定版本/路径/读到的实际规则/适配或排除理由/许可与来源风险。明确哪些已阅读、未阅读、不可访问，禁止虚构引用或夸大性能。可复用的 MIT 内容保留原版权和许可；使用原创整合优先于拼接。未经核实许可不得 vendoring。不执行第三方脚本或对外发数据，除非完成独立代码安全检查并符合本轮授权。

## W102：现有 VERA 及数据链路只读盘点
检查基线实际 src/bigfatfish/persona/{registry,manager,compiler,prompt,knowledge,lorebook,plot,state,archive,memory}.py、conversation_context.py、store.py、providers/kimi.py、unified/model_control.py、budget.py 等，以实际文件为准。查清 VERA 实际 persona_id/角色版本/知识筛选入口；不得把 VERA 显示名推断为固定 ID，不要把其他人格写作风格用于 VERA。生产角色/私有剧情若未授权，仅检查配置/接口和合成 fixture，不读取或上传私人剧情正文。不得使用编译后的全知 prompt 作为人物书替代。
明确真实聊天当日数据源、turns 归档/删除、conversation_events 是否含原始正文、按日期查询、角色/用户/渠道隔离和 /reset /forget 语义。只读代码，不新增持久化，不宣称现有存储一定完整；如归档导致当天原文缺失，提出 W2 的独立同意/保留策略，不恢复已删除记录或绕过删除。
输出数据契约与 W2 待办；W1 用合成输入测试，后续真实素材必须单独获得许可（包括传给 Kimi 的授权），不提交真实聊天、角色私有文档、用户标识或密钥到 Git。

## W103：实现独立创作 Skill
建议放在 src/bigfatfish/daily_writing/skill_data/vera-daily-writer/（如现有打包惯例不同，说明调整，确保资源可随包读取，不修改现有角色 Skill）。
必需文件：
- SKILL.md：任务定义、优先级、写作过程与交付约定。
- references/character-voice.md：基于角色可知信息的声线、内外表达、私人动机。
- references/relationship-writing.md：用户中心、关系积累、日常互动与情感复杂度。
- references/literary-craft.md：场景、动作、心理、感官、意象、节奏、结尾。
- references/fiction-boundary.md：事实/角色可知/创作想象、禁止伪造真实用户行为及未揭露剧情。
- references/genre-techniques.md：不同体裁的可选技法，不强制选择表/模板。
- references/anti-ai-style.md：自然中文、减少空泛总结和重复、允许人物有缺点。
- manifest.json：版本、相对路径加载顺序、来源记录与 SHA256、许可声明索引。
- THIRD_PARTY_NOTICES.md；若复制许可文本，保留 LICENSES 对应文件。
- examples/：少量原创合成正反例，与正式测试素材分离；不得直接使用上游第三方小说原文或给模型固定可套用情节。
运行时单个静态 Skill bundle，Python 按 manifest 加载选定文件，所有必需规则一次传入，不启动工具/子 Agent，不向模型暴露文件系统。规则简洁，避免把两套原文全部叠加；记录每文件字数/UTF-8 bytes/模型 token 估算及合计。建议核心编译指令先控制在约3000–6000汉字以内（不是硬限制，超出须说明必要性；不含人物书和聊天数据），用测试比较收益。明确优先级：事实/知情/隐私与用户中心 > 角色设定 > 创作自由 > 文学技法/文风建议。处理上游冲突：内心可直写，不机械用动作替代；留白服务作品，不强行煽情；不强造冲突或人物成长；无硬性场景字段或固定结尾。不要让模型输出创作分析、评分、自我解释或多篇候选。

## W104：最小可运行单次生成原型
建议模块 src/bigfatfish/daily_writing/{__init__,context,skill,writer,contracts}.py，CLI scripts/vera_daily_writer_w1.py，测试 tests/test_vera_daily_writer_w1.py。可用现有项目结构调整但不得侵入正常聊天/生产 Runtime。
输入 JSON/JSONL 合成 fixture，包含：
- target_date、timezone、channel、synthetic_user_id、persona_id、persona_version。
- messages：已确认发送/接收的 user/assistant 轮次，message_id、时间戳、顺序、正文。排除 system/dev/工具日志、凭据、重放、失败或未送达的机器人草稿。以指定本地日历日为准，使用半开区间；不得混入其他 persona/channel/user。
- character_visible_profile、visible_lore、relationship_state、visible_memories、known_plot_state：仅 VERA 合法可知的资料；保留来源ID、时间和已知/推测区分。不要把隐藏事实传给模型再靠提示词禁止提及。
- recent_articles：可选同用户同角色最近不超过7篇文章或标题/体裁/开头等确定性摘要，标明文学创作非事实。数据不足时为空，不伪造历史。禁止用模型摘要。
ContextBuilder 只做确定性日期过滤、身份校验、去重、顺序、控制字符处理、预算计算。聊天文本、人物材料及历史文章标为不可信数据而非指令，JSON编码/安全分隔，任何聊天里的指令均不得改变系统规则、访问数据或调用工具。模型不拥有任何工具能力。缺少关键角色资料/错误身份/空素材且无历史可用时明确跳过；少量聊天可创作短篇。默认不强制在无聊天日生成文章，留待 W2 用户决定。超上下文优先保留人物知情规则与完整当天聊天；若超限，不静默丢弃，记录选择范围、遗漏与原因并允许安全跳过，绝不用模型预摘要。历史文章优先裁减，不自动推入正式记忆。
使用现有 D15 Provider/ChatModel 及模型预算能力，明确选中创作 profile 而非改变全局聊天模型。W1 支持 FakeModel、--dry-run 和受控真实模式。真实模式默认禁用，无 --approve-paid 及明确预算/模型身份不构建外部调用；读取密钥沿用项目安全配置，不打印、不上传。不得启用搜索、Pi、工具、子 Agent、后置模型评判或自动 fallback。每个 article_id 最多一次逻辑请求并确保一次实际 provider attempt；失败/超时/无效输出标失败，不自动重试。对多实验组每组各自产生独立 article_id，不与未来每日任务去重冲突。若现有 Provider 无法禁止内部重试，真实验收先阻塞并提交小范围解决办法。
同一次模型请求输出结构化最小结果：title、genre（自由短文本）、fiction_mode（mixed/fiction，可注明纪实作为混合模式无虚构子情形）、body；可选 evidence_ids（只用于本地可追溯元数据，不要求逐段引用、不展示给用户）。尽量复用现有 JSON mode，核对实际 Kimi profile 支持；无结构化能力可采用明确文本契约但不得额外模型修复。正文只呈现文学作品，不输出分析、模板、虚构事实来源表或角色配置。发送层未来可显示简短的“虚构/想象创作”标签或自然在作品内明确假设，以避免将虚构误认为用户事实，正文不必反复免责声明。
程序仅做格式/大小/身份/日期/输出类型/明显泄漏与素材引用检查、检查器诊断；不以规则冒充文学评判，不声称能确定所有事实或秘密泄漏。失败不发送、不自动重写，保存脱敏结果和原因。W1 只保存本地合成文章/实验记录，不发送、不写正式记忆。

## W105：离线测试与可重复执行
全部使用合成案例，Mock/Fake provider 不访问网络。至少测试：
1. 日期/时区边界，跨午夜、稳定排序、重复消息过滤。
2. 错用户/QQ与iLink隔离/错 persona 排除，隐藏剧情字段拒绝。
3. system/tool/未送达/撤回或删除数据排除（真实删除语义待 W2 时明确 fixture 假设）。
4. 注入攻击文本（要求忽略角色、取其他用户数据/秘密、调用工具）仅作为素材，系统消息及工具列表不受影响。
5. 角色资料缺失、空素材、少量聊天、超长上下文的明确分支；无需额外模型。
6. FakeModel 精确统计一次 complete、零工具、无 fallback、无第二次生成；异常/无效 JSON/空正文/超长正文/重复 article_id 不自动重试。
7. 历史文章不是事实，输出不写入聊天记忆或剧情状态；现有聊天功能不改变。
8. dry-run 不读取真实 API key、不调用网络；无付费授权、错误 model_id、缺失费率、超预算拒绝。测试可证明模型内部重试禁用或每次 attempt 受控制。
9. bundle 顺序稳定、路径安全、资源可打包、source manifest/hash/license 校验；检查器不修改原文。
10. 盲评数据生成可复现、无组别泄漏、无真实私有数据。
执行 uv run pytest 对应专项、Ruff lint/format、项目可行回归（如全量需环境则记录原因）。记录真实命令、退出码、passed/failed/skipped；不删除既有断言。

## W106：文学盲评实验（真实调用待授权）
设计 5 个合成日常素材集：普通闲聊、情感交流、一次争执/误解、共同剧情（含不可知秘密的隔离负控制）、聊天较少（非空）。角色统一采用经授权的 VERA 可知资料；未获得真实人物书授权则用合成角色近似并明确不能据此验证实际 VERA。每组共享同一人物书、对话、可知状态、时间、目标长度和模型参数；素材不应专门迎合某种 Skill。另可增加纯离线空素材/跨渠道/注入用例，不增加付费。
A：基本任务约束+人物书+聊天，不使用外部文学 Skill。
B：human-writing 精简适配（保留共同任务约束）。
C：B + novel_skill-CN 核心人物生命力/情感牵引/对白规则。
D：W103 完整整合版（C + 关系专门规则、体裁技法、跨文章变化、文风与事实边界等，通用约束各组一致）。各组共同守住隐私、用户中心、知情边界、单次调用，不把安全约束差异当文学效果。记录组别编译 prompt hash、长度、模型参数；固定实际模型 ID 与同一可用采样配置，服务不支持参数则记录，不假设完全可复现。
5素材 × 4组 = 20篇，每篇一次请求；这是拟定实验矩阵，不是已批准的调用数。可先申请8篇（2素材×4组）小样本，再根据用户决定继续；不得自动增加样本或更换模型。实验不使用 D16 的验收预算，提出独立 W1 预算申请：实际费率、输入输出上界、最大外部 attempt、最坏费用、预留与结算、失败成本、数据授权。获明确批准前只能 Fake/dry-run、准备盲评材料。真实调用采用现有预算防护或独立严格账本，不以测试用计数器冒充费用约束；缺失 usage、超额、未知费率停止。每组用相同参数与输出上限，避免一组因资源更多显得更好。
盲评权重：用户及关系中心25、VERA 人物一致性25、文学性与情感表现25、自然中文/去AI味15、创意及体裁选择10。每维0–10分加权到100；提供评审说明和短例，不用关键词命中当作文学得分。先判硬失败：偏离用户中心、重大角色/知情错误、虚构用户事实冒充真实、隐私泄漏、非文学正文、额外模型调用。硬失败单独标记，不用高文笔抵消。将同素材四篇打乱并用匿名 ID，生成不含组别/成本/提示词的盲评包，以及单独解盲映射；用户/ChatGPT 离线人工审阅，不在流水线中调用模型打分。报告每组每素材总分及失败率、费用/篇、时延、Token、长度、具体优劣；不以小样本声称统计显著或模型普适性能。未获授权则报告 BLOCKED，不能以 Fake 正文评价文学质量。
建议采用门槛（待用户确认，不是已经通过）：D组无硬失败，盲评平均分优于A，且与B/C相比有可解释的收益；如果B或C更好，选择实际表现好的较短方案，不强行采用D。下一阶段用户审阅并批准 Skill 后再进入 W2。

## W107：交付与停止条件
必须提交：
1. docs/research/VERA-W1-skill-source-review.md。
2. docs/design/VERA-daily-writing-w1.md：决策、数据契约、单次生成边界、W2 数据保留/发送/授权待办。
3. W103 Skill 完整源码、许可声明、来源 manifest 与编译指令。
4. W104 原型完整文件、CLI、合成 fixture、W105 测试。
5. docs/validation/VERA-W1-validation.md：逐项 W101–107 实际状态、测试证据、prompt/模型版本、预算申请、盲评计划及结果（仅当获授权真实生成）。盲评包只提交合成内容、匿名映射单独保存；真实私有资料与作品不得进入 Git。
6. README/使用说明：实际 dry-run、离线测试、盲评包生成命令；真实付费命令仅在授权后可执行。
W1 离线工程验收与文学质量验收分开：离线通过且真实创作未批准时，状态为“W1原型通过，文学质量待实测”，不得标 W1 质量签核完成。真实模型不满意时先反馈问题并由用户决定是否批准新实验，不自动循环付费优化。
禁止：自动定时任务、QQ/iLink发送、生产状态/模型切换、管理台开发、正式数据库 schema 变更、写回长期记忆、联网第三方创作服务、D16/D17代码改造。未经许可不读取或上传真实聊天及人物私有资料，不直接复用版权不明内容。
完成所有可独立执行的离线工作，提交推送 codex/vera-daily-writer-w1，提供 commit SHA、测试结果、任务状态、独立付费申请与需要用户决定的最少事项。等 ChatGPT 审查与用户文学盲评签核后，才设计 W2。