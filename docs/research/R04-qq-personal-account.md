# R04 · 独立普通 QQ 账号接入调研

核查日期为 2026-12-01（北京时间），代码基线为 `2abd72e`。目标是一个普通 QQ 号由两个或更多好友直接添加并私聊。首轮验证文字、身份和路由，候选按任务书优先核查 LLBot + OneBot 11。QQ 开放平台使用独立机器人身份，作为作者接受身份差异时的备选。

## 版本与供给

| 路线 | 12 月 1 日核实结果 | 结论 |
| --- | --- | --- |
| LLBot + OneBot 11 | 宿主正式发布 v9.0.8，GitHub API 显示 11 月 29 日 22:49 发布。迁移后的独立 CLI 仓库为 `LuckyLilliaDev/LuckyLillia.CLI`，v2.1.6。旧 `LLOneBot` CLI Release API 返回 404。宿主、独立 CLI 都公布 macOS ARM64 与 Linux ARM64 产物。npm 最新 NTQQ 和 OneBot 插件分别为 1.0.5、1.0.4，与前轮审阅相同。 | 首选实号核查候选。普通号登录仍依赖单独的 NTQQ 包及原生库。宿主发布更新未解决前轮发现的问题。 |
| NapCatQQ + OneBot 11 | 最新 Release 与 NapCat-Docker 仓库接口均返回 404。此前已存档项目结束公告。 | 可参考接口历史。当前没有核验到适合新部署的上游分发。 |
| Lagrange V2 / Lagrange.Milky | Core 主分支元数据仍显示 11 月 17 日最后推送。新版面向 Milky。 | 需另外复核组件许可、签名服务数据流和 Milky Linux ARM64 发行。 |
| acidify / Yogurt | 第三轮已单独核查源码、签名服务及 ARM64 构建。本轮 Yogurt 最新版本 API 返回 403，无法以这次请求判断版本更新。 | 保留为 Milky 备选研究。 |
| 腾讯 QQ 机器人 | 官方起步文档支持与机器人单独对话。规则允许其他用户添加机器人，受认证和管理规则约束。 | 平台支持的候选使用 AppID 和开放平台权限。对外开放、事件及主动发送以实际获批权限为准。 |

[LLBot v9.0.8](https://github.com/LuckyLilliaDev/LuckyLilliaBot/releases/tag/v9.0.8) · [CLI v2.1.6](https://github.com/LuckyLilliaDev/LuckyLillia.CLI/releases/tag/v2.1.6) · [NTQQ 1.0.5](https://registry.npmjs.org/@luckylillia-dev%2Fplugin-nt-protocol/1.0.5) · [OneBot 1.0.4](https://registry.npmjs.org/@luckylillia-dev%2Fplugin-onebot11/1.0.4) · [NapCat 结束公告](https://github.com/NapNeko/NapCatQQ/commit/105f38e) · [Lagrange V2](https://lagrangedev.github.io/Lagrange.Doc/v2/) · [此前 Milky 审阅](../qq-milky-research.md) · [QQ 机器人起步](https://bot.q.qq.com/wiki/develop/api-v2/) · [腾讯 QQ 机器人使用须知](https://rule.tencent.com/rule/202603270003)

## 本机和 Mac 包

- **本机读检**。macOS 26.6.2（25G83）、Apple Silicon ARM64、Node.js v26.12.1（darwin/arm64）；官方 QQ 7.0.0（52194）是 Universal 二进制，签名元数据的 Team ID 为 `FN2V63AD2J`。Docker Desktop 4.97.0 引擎 29.9.2 返回 Linux ARM64。此前 Linux ARM64 Node 容器已经实跑。本轮两个运行环境均未运行 QQ 协议端。
- **下载校验和静态检查**。从 LLBot 官方 Release 取 macOS ARM64 CLI 归档 2,341,956 字节，SHA-256 为 `9252735c228d83ff470054a48a26ce6f8f16104738c10c0a2da63817b6f04163`，与 GitHub API 一致。归档内的 CLI 启动器为 ARM64 Mach-O，签名为 ad hoc，无 Team ID。归档包含宿主 JS、WebUI 和其依赖，未打入普通号 NTQQ 插件。随包启动脚本包含清除该启动器扩展属性的操作。本轮未执行启动脚本或任何包内程序。随包默认配置中，正向 WS 的 `host` 为 `127.0.0.1`，端口 3001，服务默认未启用且 Token 为空。配置模板可读，实际监听仍需实跑检查。独立 CLI v2.1.6 的 Mac 产物公布摘要 `dfc467c0bc3e589a9fde92e45875ae1036711ebe402b9af66246a7efaa1b3df6`，只核查发布元数据。
- **普通号登录链**。先前针对当前同版本 NTQQ 插件已验 npm 完整性和发布签名。PMHQ 上游 11 月 10 日归档，Mac 原生第三方库的独立构建与签名链尚未核实，直连认证包含非腾讯签名服务数据流。Linux 容器与云部署可隔离宿主，却仍使用需要单独核查的原生依赖和账号协议。节点可用、归档来源和真实 QQ 双向收发是三个独立的证据。
- **平台范围**。本轮从腾讯发布的七页正式 PDF 本机核对第 8.2.3 节第（3）及（5）项，涉及非人工发送和非正常登录。普通号持有人同意与平台允许第三方接入需要分别核实，本轮未找到腾讯授权 LLBot 自动登录和发送普通号消息的材料。QQ 开放平台的机器人身份有独立文档和认证要求。任务书提到主动发送文档历史口径不一致，本轮未取得机器人权限进行验证。后续试验以官方已授予权限和手机送达为准。 [腾讯 QQ 软件许可及服务协议](https://private-70457.njc.vod.tencent-cloud.com/902a63d1-8683-11f0-b83f-f69ce6aefb15)

[固定宿主发行元数据](https://api.github.com/repos/LuckyLilliaDev/LuckyLilliaBot/releases/tags/v9.0.8) · [固定 CLI 源码](https://github.com/LuckyLilliaDev/LuckyLillia.CLI/tree/v2.1.6) · [PMHQ 归档](https://github.com/linyuchen/PMHQ) · [前轮可追溯性、npm 签名及数据流证据](../qq-gateway-security-review.md)

## 阶段判断

QQ01 已完成本机与候选发行件的静态审阅，真实扫码暂受平台许可和原生登录链复核阻塞。QQ02 已具备只连本地 OneBot 的隔离探针与模拟回归，真实双向矩阵仍待执行。正式适配器、人格试聊和部署在两位好友各自确认手机收到回复之后进入。 [设计与试验范围](../design/D04-onebot-channel.md) · [验收与运行说明](../validation/D04-qq-real-message.md)
