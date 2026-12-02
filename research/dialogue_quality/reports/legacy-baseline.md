# D11 现有引擎基线

基线 `3f764c8`，`Bot.chat`、DeepSeek SDK、临时 SQLite、角色组装、输出整形和持久化使用实际程序。HTTPX 传输返回固定的合成文本。快速筛查的 12 个固定历史案例有 12 个模型请求，追加了各角色身份检查及关闭 Director 的诊断组合。

| 组 | 样本 | JSON 请求 | 输入正文字符区间 | 结构化约定估算 Token |
| --- | ---: | ---: | ---: | ---: |
| VERA v6 与 Director | 6 | 6 | 3057–3509 | 1186–1190 |
| VERA v6 关闭 Director | 6 | 0 | 2285–2737 | 295–299 |
| TAFFY v1 | 6 | 0 | 1518–1768 | 0 |
| Default v1（人格集） | 1 | 0 | 412 | 121 |

结构化约定列为本地 PromptBuilder 的分层估算。该层也会归入纯文本回复指令。输入字符来自 SDK 实际请求体。两项都不同于 DeepSeek 账单 Token。每个快速筛查的固定标记均经过回复解析、整形、分段预览和 SQLite 写入。用固定标记无法评价整形对真实文本的影响。

- `persona/dialogue.py::generate` 在数值互动事件、叙事检测周期、可用的剧情线索、Director 四种条件中的任一种为真时进入 JSON。剧情资料存在只是有限视角的前提，哪怕关闭 Director 也可能由可用线索触发 JSON。无效或空 JSON 会退回文本请求，失败前已经结算的用量继续保留。
- `persona/prompt.py` 在结构化轮只将模型请求中的历史 assistant 文本包一层 `reply/interaction`。落库仍走处理后文本。历史裁剪可能省略较旧对话，最贴近当前话题的动态样例综合近期内容和当前双字词面得分。S12 的固定示例仍在，未命中动态样例。社交语境精准性要通过盲测验证。
- 取得模型原文后先解析结构化字段，再执行 `persona/style.py::shape_reply`、剧情保护和来源校验。运行时传输可进一步分段。线上持久化以成功送达为准。离线程序记录原始模型替身、处理后的正文、分段预览及 SQLite 文本。
- 实际线上 QQ 固定程序为 `0d815d1`，部署记录为 `3f764c8`。该基线以仓库实际卡版本及 `deepseek-flash` 模型构造器运行，所有请求显式禁用 thinking。VERA 为 temperature 0.48。实验最大输出 900，模型供应商真实 Token、费用和延迟待付费实验。 [当前模型规格](https://api-docs.deepseek.com/quick_start/pricing/) · [Thinking 协议](https://api-docs.deepseek.com/guides/thinking_mode/)
