# TAFFY V1 Hybrid · 验收与盲测

基线 `df748c7`。验收时间 2026-12-01（北京时间）。`ace_taffy` v1 已完成候选配置、自动化回归、独立 SQLite 试聊和真实模型合成对照。正式微信已获作者授权并完成部署，真人对话待验收。

## 自动化与提示词

应用及 TAFFY 语料全量回归共 219 项。专项覆盖私有人格授权及撤销、同发送者不同渠道账号、default 与 TAFFY 的近期对话及长期记忆隔离、重启恢复、提升版本与回滚、停用和重新启用、隐私撤回、本地计算器，以及全局开启 Story Director 时 TAFFY 不启用剧情。与候选匹配的误放剧情文件会使重载失败，原配置继续可用。VERA V6 配置和库内 default 配置没有更改。另行使用独立控制台数据库完成审批、同意、授权、切换和演练回复。

八个 D 组请求均完整组装 3 组固定示例、核心、关系、场景和提醒。动态示例按话题与近期对话选择，“嗯”一类短消息可借助上一轮。真实调用返回正常，DeepSeek 接受既有 V6 的提醒位置。合成片段的实际层次如下。

```text
system  基础规则 / Character / Relationship / Scenario / Voice / Dialogue Examples
        固定示例 3 组，按相关性追加动态示例（如 a-way-around）
user    我把伞忘在公交车上了。
assistant 是下车以后才发现的吗？
system  Character Reminder（可信角色配置）
user    嗯。
```

上面只展示合成请求的层次。每次请求的完整 Prompt、字节预算和字段追踪在本地 `deepseek-flash/assembly-private.json`；盲测文件不含角色配置或分组密钥。

## 真实 DeepSeek 对照

8 个独立合成场景。每个场景为四组预置逐字相同的 1–2 轮历史和最终用户消息。使用相同的 `deepseek-flash` 请求模型、非思考模式、360 输出 Token 上限、18,000 字符上下文上限、初始关系、角色知识、工具关闭、SQLite 路径及回复整形。A/B/C/D 每组 8 次，按场景轮换顺序并用随机字母盲化。A 与 B 是固定版 Skill 表达原则的短文本适配，不运行上游程序。C 与 D 中的样例均为原创。实验不复用生成回答作为其他组的历史，故未评价自由滚动的长对话稳定性。

| 组 | 变量 | 成功 | API 输入 | API 输出 | 缓存命中输入 | 中位延迟 | 初评 / 16 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 最小 Skill 适配，保留自称约束和场景猫尾配额 | 8/8 | 3,996 | 251 | 1,920 | 1.18 s | 8 |
| B | Skill 的微信私聊适配，保留语气词实验变量 | 8/8 | 3,876 | 256 | 2,176 | 1.20 s | 9 |
| C | 语料语言画像及五组互动结构样例 | 8/8 | 3,844 | 369 | 2,048 | 1.27 s | 12 |
| D | Hybrid，完整示例、语体和角色提醒 | 8/8 | 8,299 | 310 | 4,608 | 1.35 s | 13 |

32 次请求均有回复，记录到的接口失败为 0。实际输入 20,015 Tokens、输出 1,186 Tokens。调用前按缓存未命中高峰价与保守 Token 上界预留 $0.04315；按实际用量且全部按未命中高峰价估算 $0.00743，低于经作者批准的 $0.10。延迟由脚本从发起请求到返回计量。 [DeepSeek 官方价格](https://api-docs.deepseek.com/quick_start/pricing/)

Codex 在解盲前按各案例核心目标给 0–2 分。D 在极短承接、接梗、话题联想和误会处理较好，比如能从杯底小门继续联想到喝完和洗杯时才会分别看见的差异。D 与 C 总分只差 1 分，每轮平均输入约 1,037 对 481 Tokens，当前证据不足以确认 Hybrid 整体更自然。D 在明确拒绝后停止原活动但紧接着给出新问题；严肃场景用“肯定”断言用户感受；遇到“刚关播吗”承认这里没有直播，却没明确披露是非官方 AI，并一度用错指代。A/B 都出现“猫尾一甩”等动作文字。四组都存在身份或经历边界的细节问题，真人试聊需重点看这些场景。单次样本和单一评分者只用于定位问题。

本地私有输出目录为工作区的 `taffy-v1-private/hybrid-v1/deepseek-flash/`。向盲评者提供 `blind-replies.json` 即可，`reveal-key.json` 和初评 `initial-rubric-private.json` 单独保存。每条包含实际回复、状态、Token、缓存输入和延迟。SC 边界检查结果在相邻 `sc-quote-boundary-audit.jsonl`。研究原始数据只留本机。

## 隔离试聊及回滚

在候选 Git 工作树运行以下命令，以全新 SQLite 和项目 CLI 演练。切换目录后，项目环境从指定工作树解析，运行配置从试聊目录加载。

```sh
repo="$PWD"
trial="$(mktemp -d /private/tmp/taffy-trial.XXXXXX)"
mkdir -m 700 "$trial/personas"
cp "$repo/characters/taffy/ace_taffy.json" "$trial/personas/"
cd "$trial"
DATA_DIR="$trial/data" PERSONA_DIR="$trial/personas" AGENT_TOOLS_ENABLED=false \
  uv run --locked --project "$repo" bigfatfish run --channel console --demo
```

在终端发送 `/status` 取得申请编号，阅读隐私说明后连续输入两次 `/consent`，确认收到“已记录同意”。本地演练自动把终端操作用户识别为管理员，可发送 `/persona-admin grant ace_taffy <申请编号>`，再发送 `/persona ace_taffy`、`/persona info` 和试聊文本。用 `/quit` 退出。演练使用演练回复。需要真人通过终端试用 DeepSeek 时，在隔离目录创建 0600 的 `.env`，填入实际密钥，并把终端的申请编号加入 `ADMIN_IDS`。沿用同一隔离目录重启并去掉 `--demo`，完成同意和授权。若走微信，获得作者同意后在同一隔离目录为独立试聊账号执行 `ilink-login <别名>`，启动 `run --channel ilink`，通过微信 `/status` 取得编号后配置管理员、批准用户、取得同意及授权。不同进程不能同时轮询同一账号。

紧急停止候选可发 `/persona-admin disable ace_taffy`，重新开启用 `/persona-admin enable ace_taffy`。试聊进程用 Ctrl+C 停止。试聊数据库仅包含试聊数据，未加载生产凭证、会话或配置。

## 正式部署与授权（2026-12-01）

统一 LaunchAgent `com.bigfatfishbot.unified.ilink` 已运行提交 `d76bc71`，新进程 49980。旧进程 94682 排空后退出。三个现有 iLink 账号 owner、friend1、friend2 均完成上线后的服务器轮询，沿用原绑定和消息游标，无需重新扫码。

进程加载 default v1、VERA v6 和 TAFFY v1。SQLite 继续使用原 v9 文件，无迁移。切换时核对完整性和外键，确认 3 位用户、44 条近期对话、58 条记忆、2 条持久化人格选择均保留。VERA 角色卡、私有剧情库、环境和微信凭证的文件散列一致。私有备份目录 `data/backups/taffy-v1-20261201-161020/` 保存切换前和排空后的两份一致性备份及原 LaunchAgent。

TAFFY 仍为私有人格。按作者要求，三个当时存在的用户均获授权。逐用户验证 `/personas` 可见，原人格选择、审批状态和存储同意均保留。用户可发 `/persona ace_taffy` 切换。此项核验包含真实连接和生产权限验证，真人消息收发及角色表现待体验。

若只需停止 TAFFY，管理员发送 `/persona-admin disable ace_taffy`。若需回滚程序，先让统一 LaunchAgent 优雅退出并确认释放实例锁，再恢复备份中的 `previous-launchagent.plist`，将 `ace_taffy.json` 移出加载目录，启动原 LaunchAgent 并核对三路轮询。沿用当前数据库、最新游标和凭证，以保留上线后的数据。

## 微信单账号回复故障（2026-12-01）

北京时间 16:14 和 16:18 的测试消息均进入处理，负责人手机均未显示回复。后一次在统一 LaunchAgent 优雅重启后复现，三个账号已重新连通。负责人确认其他账号能收到回复。`/status` 不调用模型，也不走角色回复生成。

诊断版 `6e33581` 通过 221 项回归后上线。在北京时间 16:22:22 的负责人探针中，腾讯 iLink `sendmessage` 返回 HTTP 200、`ret=0`，无 `message_id`。这一回包未提供手机送达凭据。记录只保留账号别名、状态码和消息标识存在性。数据库、微信凭证和游标继续沿用。 [腾讯发送源码](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/api.ts) · [同类单账号故障反馈](https://github.com/Tencent/openclaw-weixin/issues/411)

对受影响的绑定发送一次官方启动通知，平台返回 `ret=0`。16:23:49 复测仍为 HTTP 200、`ret=0` 且无 `message_id`。继续排查需要微信侧核查该账号的下行投递。 [启动通知接口源码](https://github.com/Tencent/openclaw-weixin/blob/main/src/api/api.ts)
