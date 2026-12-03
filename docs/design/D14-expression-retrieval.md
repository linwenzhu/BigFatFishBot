# D14 表达检索离线实验

| 路线 | 适用性 | 本轮状态 |
| --- | --- | --- |
| SQLite FTS5 + BM25 | 内置排序可复用。中文先拆二字词，减少整段中文无法精确命中的情况。 | 已实测。 |
| BM25 加场景概念及短历史 | 低成本识别同义场景、短句省略和话题延续。词表覆盖度决定上限。 | 已实测。 |
| BAAI 中文小型 Embedding | 模型卡提供中文特征提取和本地运行路径，可作为后续语义比较。 | 本轮未下载模型权重及执行推理。 |
| SillyTavern Dialogue Examples | 适合经过人工审核的少量表达块，与当前原生运行路径兼容。 | 确认了原生注入机制，动态语料未接入。 |
| MaiBot 表达选择 | 向量意图和 MMR 可为同类表达多样性提供参照。 | 核对上游说明和选择钩子，本轮未重新部署。 |

[SQLite FTS5 文档](https://sqlite.org/fts5.html) · [BAAI 模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5) · [SillyTavern 角色卡文档](https://docs.sillytavern.app/usage/core-concepts/characterdesign/) · [MaiBot 官方变更记录](https://docs.maibot.chat/en/changelog/) · [MaiBot 插件选择钩子](https://github.com/Mai-with-u/maibot-plugin-sdk/blob/main/docs/guide.md)

用 `python -m research.dialogue_quality.d14_expression` 可复现 9 项合成留出查询。TAFFY 和 VERA 使用独立内存索引。原型只接受独立开发或人工修正集的合成材料，拒绝真实私聊、未知来源和留出输入。

仅中文二字词 BM25 在 Top-1、Top-3 分别命中 1/9、1/9。加场景概念与近两条短前文后分别命中 8/9、9/9。覆盖日常口语、游戏、反话、拒绝与纠错、情绪诉求、队友关系以及多轮省略。查询用时为本机亚毫秒级。本组人工构造的合成样本很小，结果只说明当前规则对这些查询有帮助，无法验证真人聊天的检索与回复质量。表达原型没有线上调用入口。
