# VERA W1 创作 Skill 源码复核

核对 GitHub 固定对象中的实际文本，以 bundle 的 `manifest.json` 记录每份来源的 Git blob SHA。这里只归纳方法，执行指令和例子全部重写。与 W1 无关的上游运行脚本、长篇工程工作流和私人数据均未运行或载入。

## human-writing 1.2.0

[锁定版本 288297b6](https://github.com/KKKKhazix/human-writing/tree/288297b6c2d9b6df23e0ceb64888443f15cfbcc3/human-writing)，以下均已读取。

| 文件（仓库根相对路径） | 读到的写法与 W1 取舍 |
|---|---|
| `human-writing/SKILL.md` | 先数能托住文章的真实材料，获准虚构另算；自然中文依说话人、材料和段落运动。用具体素材决定篇幅，舍弃五件材料硬线、追问和联网补证。 |
| `human-writing/references/fiction.md` | 当场诉求形成动作和选择，空间和信息经视角出现，台词改变相处，结尾有后效。用于小场景和有限视角，不要求每天发生转折。 |
| `human-writing/references/reality.md` | 分开可证事实、当事人自述、他人概述、判断和未知。借用于事实/归属边界，舍弃新闻式查证及落款。 |
| `human-writing/references/formats.md` | 第一人称叙事靠经历，剧本靠口可说出的对白与可演动作，诗歌允许行距和特殊节奏。改为可选手法，语体由模型选。 |
| `human-writing/references/forum-prose.md` | 说话位置、与眼前读者的关系、中文词序和照应决定读感。借节奏和照应，不移植论坛人设及论证流程。 |
| `human-writing/references/revision.md` | 先查谁在说、文章有没有向前，再查词句、事实和结束位置。写入一次交稿的自检意图，不启动改稿请求。 |
| `human-writing/scripts/check_prose.py` | 实际脚本用本地读入、正则、段落形状和句长等诊断，屏蔽一部分非正文区域。未执行。W1 自写的 `diagnose` 只提示重复段和汇报式收尾，不用标点、禁词或句长作文学分。 |
| `human-writing/dist/human-writing-lite.md` | 精简版保留材料、句式、递进、收尾；任务书缩写的 `dist/` 需从 Skill 目录起算，仓库根路径 404，正确路径在该固定对象可读。W1 不复制蒸馏文。 |
| `LICENSE`、`human-writing/LICENSE` | 固定版本两份相同 MIT 授权，记录版权并留存许可文本。 |

## novel_skill-CN 3.1.0

[锁定版本 def84c20](https://github.com/AlexBybye/novel_skill-CN/tree/def84c209602163dc4dd5c092547464363145f0d)，实际 Skill 名 novel-coauthor-zh。以下均已读取。

| 文件 | 读到的规则与 W1 取舍 |
|---|---|
| `SKILL.md` | 作者裁定重大剧情、角色与读者分开知情、选择流程入口。采纳知情归属和边界；排除章节批次与委派。 |
| `references/emotional-immersion.md` | 关系牵连、可进入的心理、可感空间和情绪历程。新规则反对始终靠动作隐猜，保留清晰的私人念头，也避免旁白逐句翻译对白。 |
| `references/character-vitality.md` | 角色独立推演、不完美行为、表达习惯可随关系和压力变化，观测证据与情节条件决定是否需要余波。用于沈见微的内外差别，不硬造缺点或冲突。 |
| `references/six-dimension-quality.md` | 心理、情感充分性、声音连续性、场景轻重和因果关联。用作盲评中的阅读观察，不将上游六维清单变成机器评分。 |
| `references/lived-scenes.md` | 私心进入交流，手边小事穿过几轮对话，身体感觉改变注意力。采纳情境连续性，避免感官清单。 |
| `references/dialogue.md` | 先看开口理由与对话的整场作用，区别真回应、机械应答、不同认知和听众。用于关系摩擦与主动性。 |
| `references/narrative-variation.md` | 辨别跨章结构同构，按叙事重量决定长度，可平收、悬搁或硬切。转为跨作品避免重复，不做长篇窗口和钩子配额。 |
| `references/novel-humanizer.md` | 表达整理时保留事件、已知/误信、叙述者口气和悬念显著度。用于写作时的事实纪律，排除第二次润色。 |
| `references/style.md` | 风格从作品原有语料、用语与反馈而来，内心须有独立内容。迁移原则，排除项目特有称呼、符号硬约束。 |
| `references/prose-exemplars.md` | 用场景所需的视角、反应与日常动作作对照。只吸收例子的功能，不复制任何小说段落。 |
| `references/character-design.md` | 记人物欲求、识别习惯、关系差异、能力盲区和当前所知。用作理解已获准的人物书，不重做沈见微设定。 |
| `references/dialogue-audience.md` | 插话、回忆、客套在不同听者面前有不同后果。用于小说中双人视角的边界和旧事的当场意义。 |
| `references/dialogue-in-scene.md` | 说话与手边动作可持续数轮；解释完仍可能没接到对方的需求。保留真实交流的摩擦。 |
| `references/memory.md` | 状态有计划、定稿等区别，来源和出现时点明确。转成只读、非事实化旧作上下文，排除自动归档和写回。 |
| `references/two-pass-workflow.md` | 区分起草与精修权限，均先确定设定和视角。采用一次成文的准备原则，第二次成文和外部评审只作为人类研究。 |
| `README.md` | 执行版 3.1.0 的入口、情感优先级与任务路由。用来互证版本，不当作替代源码。 |
| `LICENSE`、`UPSTREAM-LICENSE.txt`、`references/dialogue-only/LICENSE` | 当前与对白子模块同为 MIT。另核对 Siqi Chen 的上游 MIT 文件，保留两份不同的许可证。许可范围不推定能够覆盖嵌入的第三方材料。 |

两套风格冲突时，人物可以直接写出她知道的真实心思，不能只用动作转述，也不机械解释每句。留白由情绪和视角决定，段落及标点依实际文体取舍。未使用两套提示词原句拼接。

## 其他候选

| 固定对象及已读路径 | 判断 |
|---|---|
| [Chinese-WebNovel-Skill 96709f4](https://github.com/Tomsawyerhu/Chinese-WebNovel-Skill/tree/96709f477f4b59be856ebb10bec052dd0452b846) 的 `SKILL.md`、`references/webnovel_corpus_guide.md`、`references/modules/{character_consistency,dialogue,anti_ai_voice,transition,plot_logic,chapter_ending}/{runtime,source_index}.md` | 查动机和已知信息、对话作用、局部去模板、转场承接、以因果检查可信度和收尾变化。各索引指向多个来源，转场索引以原始整理材料为主，未查得清晰的整套许可。只参考功能，不复制源文件或读取索引指向的原始语料。 |
| [fiction-writing-prose 8693ecd](https://github.com/alt-code-ai/agent/blob/8693ecd0e1e320f7063be13e6c2ec8dffac82f6b/skills/fiction-writing-prose/SKILL.md) | 词汇、句法、感知和节奏形成叙述声线，叙述距离影响读感。只参考视角，英文示例和严格的镜头层级未移植。未在 W1 核验其许可证。 |
| [Agent Chronicle d32df13](https://github.com/yona-prt/agent-chronicle/tree/d32df132469c7c29831f268cdc1bfa28911dfcf7) 的 `SKILL.md`、`package.json` | 借鉴日记时间索引和连续性概念。包声明 MIT，固定对象根 LICENSE 未取得。SkillBoss API、安装与桥接脚本、记忆写回均不使用。 |
| [junyi-skills a55af03](https://github.com/junyifei/junyi-skills/tree/a55af03e54250bdfcc19948bcc9258108da3bc01) 的 `junyi-content-distiller/SKILL.md`、`RIGHTS.md`、`LICENSE` | 从材料记录中保留可追溯性与归属，CC BY-NC 4.0。只做方法对照，无受许可正文转用，无多阶段蒸馏。 |
| sun-style-writing | 检索可见同名仓库的可变分支，任务书没有可核的固定对象。本轮没有读取或使用其 Skill。 |

文学收益须由 W106 真实盲评检验。以上是源码规则差异与设计理由，不能作为质量或性能实测。
