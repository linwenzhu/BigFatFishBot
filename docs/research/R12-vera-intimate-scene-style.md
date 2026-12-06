# R12 VERA 专项文风调研

这次比较的是可迁移到中文微信、QQ 私聊的写法。两个上游的原始成品目标均为虚构成人文学。

## 核对的源码

| 上游及固定版本 | 文件 | 读到的设计 |
| --- | --- | --- |
| xWebt v1.1 · `84b47af` | [README.md](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/README.md) · [SKILL.md](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/SKILL.md) | 现代白话是主声线。高明确度由单独写作模块处理，正文通常采用第三人称贴身叙事。 |
| xWebt v1.1 · `84b47af` | [core/prose-rules.md](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/core/prose-rules.md#L32-L72) · [core/intimacy.md](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/core/intimacy.md#L22-L54) · [core/scene-contract.md](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/core/scene-contract.md) | 正文保留会影响下一步的动作，允许不整齐的口语，选择有信息量的感官细节。 |
| xWebt v1.1 · `84b47af` | [styles/plain-modern.yaml](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/styles/plain-modern.yaml) · [styles/high-explicit.yaml](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/styles/high-explicit.yaml#L8-L50) · [styles/first-person-comic.yaml](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/styles/first-person-comic.yaml) | 白话动词和稳定的身体称谓能让动作清楚。对白在互动进行时承担挑逗、指示或反应，表情和声音回应刚发生的事。第一人称模块提供更口语的叙述视角。 |
| xWebt v1.1 · `84b47af` | [core/context-policy.md](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/core/context-policy.md) · [playbooks/voice-call.yaml](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/playbooks/voice-call.yaml) · [playbooks/long-term-couple.yaml](https://github.com/xWebt/chinese-erotic-fiction-writing/blob/84b47af24135290cd69e51468803081b83e9faaf/playbooks/long-term-couple.yaml) | 写作包按场景选参考。通话卡用停顿和误听塑造节奏，熟悉关系卡把重点放在当前选择和对方的回应。 |
| rs-skills-lab v1.2.4 · `2c6dd62` | [README.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/README.md) · [fictional-erotica/SKILL.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/fictional-erotica/SKILL.md) | 内层入口按任务加载参考。当前动作、注意力、意愿和关系都可以推动场景，小停顿同样可以成立。 |
| rs-skills-lab v1.2.4 · `2c6dd62` | [references/language-and-dialogue.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/fictional-erotica/references/language-and-dialogue.md#L15-L142) | 分开判断对白的功能和密度。中文口语允许半句、停顿和省主语；行动者或同意不清楚时，恢复称呼。身体词选语域，再按说话者习惯落词。 |
| rs-skills-lab v1.2.4 · `2c6dd62` | [references/craft-controls.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/fictional-erotica/references/craft-controls.md#L102-L205) · [references/persona-and-continuity.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/fictional-erotica/references/persona-and-continuity.md#L207-L245) · [references/core-calibration.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/fictional-erotica/references/core-calibration.md) | 区分人物常量与本轮位置、接触和活动状态。连续动作应能从上一拍接上。校准用例识别临床清单、角色设定复述、碎段和解释式收尾。 |
| rs-skills-lab v1.2.4 · `2c6dd62` | [references/sexual-roles.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/fictional-erotica/references/sexual-roles.md) · [references/speculative-anatomy.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/fictional-erotica/references/speculative-anatomy.md) · [tests/scoring-rubric.md](https://github.com/rs-skills-lab/fictional-erotica/blob/2c6dd6277556b2721d786e495dda2e3459fad6a8/tests/scoring-rubric.md) | 行为意愿、身份与关系是不同的信息。幻想身体服从已有设定。模型产出的质量要用独立评分衡量。 |

## 迁移到 VERA 的写法

| 维度 | 适用于私聊的做法 |
| --- | --- |
| 中文措辞 | 用户明确要求露骨时，按见微当下的口气选直接身体词和动作动词。称谓在同一段保持稳定，减少为了换词而堆叠委婉语。 |
| 句式变化 | 允许一句直球、半句、短接话或单独一个有意义的动作。只在行动者不清楚时补主语。 |
| 人物对白 | 由见微直接接照晚的话，用她已有的自称和玩笑习惯。对方已经确认的互动继续沿用，遇到新的方向或信号再作回应。 |
| 动作描写 | 从上轮已有的位置、接触或话语中取一项。见微只写自己的动作，以及对方明确给出的信息。 |
| 节奏 | 每次只接当前一拍，停在一句对白或一个动作。关系历史用现有上下文承接，长篇章节的字数、固定收尾和专用账本无需移植。 |

## VERA v9 源码审查

| 现象 | 代码中可确认的机制 |
| --- | --- |
| 语气仍可能过于郑重 | `characters/vera/shen_jianwei.json` 的成年场景段强调大胆与挑逗，但未指定怎样把对白压成一句口语。广义的「直接」也可以生成解释式答复。 |
| 表达重复 | 同一卡内的 `intimate-scene-flow` 由两个相似的逗弄回合示范，`adult-desire-and-consent` 则把话题转回陈述欲望。两类示例在某些输入上同时入选。 |
| 小说腔 | `roleplay.scenario` 允许表达剧情计划，旧场景段缺少动作量与视角约束。`src/bigfatfish/bot.py` 对角色扮演卡使用通用短句规则，跳过通用 `style_instruction`，因此关键文风要写进角色卡。 |
| 日常误触发 | `src/bigfatfish/persona/prompt.py` 的 `dialogue_examples` 使用关键词和中文二字词，并在短续句借用近两轮。v9 的「情话」「更主动一点」会在日常措辞中命中。 |
| 跨渠道短消息 | `src/bigfatfish/persona/style.py` 解析长度和气泡设定，`src/bigfatfish/messages.py` 负责切分与字节上限。它们能约束传输形态，具体措辞取决于生成端。 |

以上是可由源码和合成输入复核的机制。真人对话里出现严肃、重复或小说腔的相对频率需使用固定模型实测。[修改方案](../design/VERA-v10-scene-style.md) · [对照结果](../validation/VERA-v10-scene-style.md)
