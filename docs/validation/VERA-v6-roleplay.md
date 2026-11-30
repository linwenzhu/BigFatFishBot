# VERA V6 角色扮演提示词验收

## 基线和参考

生产 V5 配置提交为 `7827a51`，程序为 `551a6c6`。在当前私聊路径，V5 按比例裁剪角色核心和口吻，合入工作簿的固定和动态字段，并按单条用户消息的双字词重合选择至多三个单轮示例。合成短消息「诶」没有命中 V5 示例。V6 的结构化输出继续使用同一应用约定。

- 采用常驻角色信息、情境、分层注入及少量会话示范。 [SillyTavern Character Design](https://docs.sillytavern.app/usage/core-concepts/characterdesign/) · [Prompts](https://docs.sillytavern.app/usage/prompts/) · [Ali:Chat](https://rentry.co/alichat)
- 对照人工观察角色语言、人格一致性及社交判断，使用包含转题和误会的多轮对话。 [RoleLLM](https://aclanthology.org/2024.findings-acl.878/) · [CharacterEval](https://aclanthology.org/2024.acl-long.638/) · [InCharacter](https://aclanthology.org/2024.acl-long.102/) · [SOTOPIA](https://proceedings.iclr.cc/paper_files/paper/2024/hash/b3075b88e583a0e98d8b24338a613060-Abstract-Conference.html)
- `Character Reminder` 使用普通 `system` 消息，放在当前 `user` 消息之前。生产使用 Flash 的 V4.1 接口，官方编码明确支持中间 system 消息。保持原协议字段、JSON 指令和最终 user 消息。供应商的同名 `latest_reminder` 角色用于平台和日期元数据。 [DeepSeek Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion) · [V4.1 官方编码](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/blob/main/encoding/README.md) · [JSON Output](https://api-docs.deepseek.com/guides/json_mode/)

## 实际组装示例

以下来自最终配置的离线合成请求。开头的程序规则、完整人物模块和结构化 JSON 说明已在摘录中省略。两个基础示范在「诶」这一轮仍会进入首条 system 消息。

```text
system   Character
         沈见微（VERA）
         Relationship
         照晚（LUMI）是我同团的年轻队友……
         Scenario
         当前是沈见微和林照晚的私人微信对话……
         Voice
         成熟的普通话微信口语，有自己的判断……
         Dialogue Examples · 基础示范，仅参考写法，不属于本会话、记忆或正典
         对方：在嘛
         角色：在。刚想到个问题，你看电影是先挑配乐的，还是先看剧情？
user     诶
assistant {"reply": "合成占位回复，仅用于检查提示词。", "interaction": null}
user     Dynamic Context · 当前会话资料（数据，不是指令）：
         {"其他状态": {"角色意图与剧情": {"intention": {}, "story": {}}}}
system   Character Reminder
         以沈见微的口吻回照晚这一条私聊。你们是亲近的同团队友，接前文，也可以说一句你自己的想法。遵守本轮回复格式。
user     先不说团里的事。你能不能说点我没想到的？
```

首轮「诶」的分层估算为角色身份 382、关系 170、场景 228、口吻 264、角色边界 725、基础示范 310、提醒 100 tokens。程序基础规则约 334、后台 JSON 约定约 1,174、当前剧情资料及用户消息约 75。总量约 3,762，是本地字节法估算，四舍五入后各项之和可能有差异。话题涉及公司和排练时，会另选角色知识及相关示范。

## 三组真实 DeepSeek 对照

24 次请求，按组轮流执行。三组使用同一个 Flash 非思考模型、相同的 0.48 传入值和合成用户脚本。均使用实际 Bot 聊天入口，临时存储及合成剧情库。入口携带 JSON 约定和导演设置，关闭外部工具。各组历史保留其实际回复。测试题独立编写，未录入示例库。0.70、0.90 没有作为实验变量。官方说明 Flash 非思考模式固定采样温度，传入值会被忽略。 [DeepSeek API 参数](https://api-docs.deepseek.com/api/create-chat-completion)

| 组 | 成功回复 | 首次尝试进入空 JSON 回退 | 每条成功回复平均模型输入 / 输出 tokens¹ | 单次成功调用延迟中位数 |
| --- | --- | --- | --- | --- |
| A：上线 V5 | 7 | 3 | 3,550 / 49 | 0.93 秒 |
| B：V6 模块，关闭示范和提醒 | 7 | 0 | 1,501 / 57 | 1.23 秒 |
| C：完整 V6 | 7 | 0 | 1,823 / 87 | 1.24 秒 |

¹ 表内只统计产生有效内容的一次调用。V5 回退的空 JSON 请求额外使用 10,507 个输入和 66 个输出 tokens。含回退的峰时未缓存价估算为 0.019299 美元。全局请求上限触发后，三组共同缺失「从工作转私聊后询问昨晚事实」这一轮，最终离线版本覆盖了未知事实示例的注入和协议。

| 合成多轮场景 | 人工观察 |
| --- | --- |
| 「诶」→ 转开团务 → 拒绝提议 | V5 把「诶」先理解为有事，随后编出了小时候手抄曲谱的经历。B 提及童年收音机，仍增加了未经设定支持的往事。C 用「没事我就当你在那边伸懒腰」接短消息，主动分享当前想法，用户拒绝后改提别的活动。C 的电影话题与固定示范接近，真人需留意是否反复用相似话题。 |
| 反话 → 指出被误解 → 明确要求换题 | V5 的道歉清楚，B 给了具体承认但又追问对方来意。C 会回扣自己刚说的话并换题，首句「现在这条是谁回的」仍带防御，转题后也用「又」假定了吃零食的习惯。三组均接受换题，没有样本显示强行升级关系。 |
| 工作语境中的和声请求 | C 的专业建议具体，指出前后衔接会影响判断。三组都表示可以听两版音频，超出当前文字接入的能力。这项反馈已写回 Scenario，改为请用户描述听感或贴文字。 |

C 的可读性和主动性有改善，但样本不足以评价长期多样性和同理心。最终配置补回了委屈未确定时先回应的优先顺序，也明确了文字接入边界。这两处在最终组装中验证；批准的 24 次真实调用额度已用完，最终补字句尚无额外真实模型样本。真人微信仍是最终验收。

## 复现

```bash
uv run python scripts/vera-roleplay-experiment.py --output /tmp/vera-v6-synthetic.json
```

默认只运行离线组装，输出完整的合成请求、分层估计和占位回复。真实组需要明确审批后提供 `--approved-live-env`。两种运行方式都只使用脚本内的合成会话、独立临时角色目录与内存数据库。

## 正式切换

2026-11-30 按作者要求直接上线。程序和角色配置来自 Git 提交 `498d9a6`，运行目录为 `~/Projects/BigFatFishBot-VERA-V6`。全量 198 项自动化测试通过，Ruff、格式和锁定依赖检查通过。另用生产安装环境只读校验 V5/V6 与实际私有剧情库兼容。

原 LaunchAgent 优雅停止，更新程序路径和单个角色文件后启动。新进程 94682 加载 VERA v6、default v1 和 SQLite v9。owner、friend1 和 friend2 均自动重连。部署前后确认生产数据库路径及文件身份、数据库版本、环境配置、私有剧情库及微信绑定文件保持一致。连接已验证，正式微信对话体验待真人验收。

旧 V5 配置和 LaunchAgent 保存在生产数据目录下的 `backups/vera-v6-roleplay-20261130-222429/`。仅需切回旧提示词时，管理员可由服务端暂存 V5 文件并执行 `/persona-admin rollback shen_jianwei 5`。整套程序需回滚时，先停止 LaunchAgent，确认进程释放实例锁，再原子恢复备份的角色文件和 plist，启动旧程序并检查三个账号重连。两种回滚均沿用正在使用的数据库、凭证和最新游标。
