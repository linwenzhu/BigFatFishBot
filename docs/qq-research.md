# 普通 QQ 号与 OneBot 11 接入调研

调研日期 2026-11-29（北京时间）。新增的发布证明、原生组件、Lagrange 和 NapCat 继任证据见 [第二轮供应链审阅](qq-gateway-security-review.md)。目标账号是能通过 QQ 号或普通好友二维码添加的个人 QQ。OneBot 11 位于机器人和接入端之间，对方使用普通 QQ 客户端。平台授权与接入端供应链均是实号试验的前置条件。

## 候选项目

| 候选 | 版本、维护及许可 | 个人账号、系统及能力 | 结论 |
| --- | --- | --- | --- |
| **NapCatQQ + OneBot 11** | 官方 `main` 的 `105f38e` 为结束公告，2026-11-12。官方 Releases 页无当前可用发行，指定文档站返回 404。历史可交叉对照 v4.18.42（2026-10-30），现存第三方镜像给出对应版本。历史为混合许可，基本代码使用有限再分发条款与非商用限制。 | 历史 NTQQ/Shell 方案支持普通 QQ 登录、好友申请/私聊、发送、HTTP 与正反向 WS。历史官方文档给出 Linux amd64/arm64 和 Mac 上 Linux 容器运行；保留的历史发布说明曾列 macOS ARM64 构建 52194，恰是本机 QQ 构建。当前可取得的来源及这对版本的实际收发均未验证。 | 保留 OneBot 11 接口设计。当前上游退出且完整发行来源难以复核，历史镜像只用于溯源。 |
| **LuckyLilliaBot V9** | 官方 v9.0.6，2026-11-29，`e10ba3e`。主项目和 OneBot 独立插件 GPL-2.0，项目方说明免费。Node.js ≥24。 | 当前拆分 NTQQ 登录和 OneBot 11 插件。上游编排指向 `@luckylillia-dev/plugin-nt-protocol` 1.0.5 和 `@luckylillia-dev/plugin-onebot11` 1.0.4（npm 只读元数据）。NTQQ 插件声明支持扫码、快速登录和官方客户端桥接。OneBot 插件公开源码支持 HTTP、HTTP SSE、正反向 WS、HTTP POST。Docker 构建目标为 linux/amd64、linux/arm64，发布同时列出 macOS arm64、Linux x64/arm64、Windows x64。 | 维护活跃，具备继续评估价值。原生 QQ 对当前 7.0.0 构建的兼容、插件原生组件与合法来源、运行恢复仍需核查。 |
| **LuckyLillia.CLI** | 旧 `LLOneBot` 页面结果不一致，现维护在 `LuckyLilliaDev/LuckyLillia.CLI`。官方 v2.1.6，`99c2cab`，2026-11-29（北京时间）。检出的标签源码可读，根目录与 Cargo 未见明确的独立许可证，CLI 可分发权利需向项目核实。 | Rust 启动器，首次运行可自动下载 Node 与 LLBot。和 LLBot 组合才提供登录、好友事件、私聊及 OneBot 11。历史文档有启动 QQ 的模式及直连模式；v9 由独立 NTQQ 插件管理登录，不能照搬旧教程。 | 仅作为候选启动方式。受控试验应先固定每个组件及来源，避开未经审阅的自动下载链。 |
| **icqqjs/icqq-onebot** | 最新 v0.6.15（2026-08-02，发布标签 `d073bed`），主分支后来仍有文档维护。检出仓库主要为发布、构建包装和文档，未能从该仓核验核心源码、许可证或完整可复现构建。 | 发布列出 macOS/Windows/Linux x64、arm64；文档列出普通账号 OneBot 私聊、好友申请、发送及自发事件。协议消息 ID 可为 base64url 字符串，纯文本段，不适合强制将消息 ID 转整数。在实机上的登录、HTTP/WS 和恢复未验证。 | 留作技术资料。发布包含未签名 macOS 运行件，来源验证不足时不安装，也无需降低 Gatekeeper。 |

来源按表序排列。[NapCat 结束公告](https://github.com/NapNeko/NapCatQQ/commit/105f38e) · [官方 Releases](https://github.com/NapNeko/NapCatQQ/releases) · [原文档站](https://napneko.github.io/) · [历史 Shell 文档](https://github.com/NapNeko/NapCatDocs/blob/main/src/guide/boot/Shell.md) · [历史许可](https://github.com/NapNeko/NapCatQQ/blob/main/LICENSE) · [保留的历史兼容说明](https://github.cnmirror.site/NapNeko/NapCatQQ/releases/) · [第三方历史归档](https://github.com/XingYunStar/NapCatQQ/releases/tag/v4.18.42) · [LuckyLillia v9.0.6](https://github.com/LuckyLilliaDev/LuckyLilliaBot/releases/tag/v9.0.6) · [上游 Docker 编排源码](https://github.com/LuckyLilliaDev/LuckyLilliaBot/blob/main/script/install-llbot-docker.sh) · [OneBot 插件源码](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-onebot11) · [CLI v2.1.6](https://github.com/LuckyLilliaDev/LuckyLillia.CLI/releases/tag/v2.1.6) · [icqq 源码分发仓](https://github.com/icqqjs/icqq-onebot) · [icqq 发行](https://github.com/icqqjs/icqq-onebot/releases/tag/v0.6.15)

## 格式、身份和掉线

协议规范支持从普通好友的 `message/private/friend` 事件读取 `self_id`、`user_id`、`message_id`，并用原事件 `user_id` 调用 `send_private_msg`。服务端先核对预期 `self_id`，消息 ID 无损转字符串，文本用纯文本段。好友申请和好友列表属于协议能力，验收中由用户在官方界面人工添加及接受。正向 WebSocket 接收更符合现有异步调度，可使用同一 WS 的 `echo` 匹配发送结果，或用 HTTP POST 发送并检查业务返回码。连接到网关与个人 QQ 在线是两个状态。WS 中断后有限退避重连并验证登录身份；协议未定义断线事件补发游标，真实验证需记录漏收和重复。LuckyLillia 新 NTQQ 插件的 README 表示短暂断线会保留机器人并更新在线状态，退出登录时清理。它未给断线事件补发或快速登录成功率的现场证据。QQ 平台会话过期后由用户本人在允许的方式下重新确认或登录；不尝试挑战绕过。 [OneBot 私聊事件](https://github.com/botuniverse/onebot-11/blob/master/event/message.md) · [OneBot API](https://github.com/botuniverse/onebot-11/blob/master/api/public.md) · [OneBot WS](https://github.com/botuniverse/onebot-11/blob/master/communication/ws.md) · [OneBot HTTP](https://github.com/botuniverse/onebot-11/blob/master/communication/http.md) · [NTQQ 插件在线状态](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol#readme)

建议实验性组件同机回环或放在私有容器网络，OneBot 对接使用独立 token；账号状态与机器人数据分开，禁用无关组件和调试日志。若登录身份未确认或发送结果不明，暂停该账号并记录事件类别，避免自动重发。云上能运行 Linux 组件仍需要重启、网络中断、用户手动重新授权的现场记录。

## 账号与供应链风险

腾讯 QQ 服务协议 8.2.3 涉及程序发送和非正常自动登录、加好友，8.2.5 涉及未经授权读取或处理数据，8.3 规定限制功能和封号等处理。普通号本人和好友同意只是用户侧条件，当前未看到腾讯针对本项目的普通号自动回复许可。腾讯客户端、插件维护方和 OneBot 项目是独立主体。 [QQ 软件许可及服务协议](https://private-70457.njc.vod.tencent-cloud.com/902a63d1-8683-11f0-b83f-f69ce6aefb15)

GitHub 安全公告 GHSA-hwvp-2633-86vg 点名旧 scope 的 `@luckylillia/plugin-nt-protocol` 1.0.0、1.0.1，且没有已修复版本。新 scope `@luckylillia-dev` 是不同的包名，仍需独立核验源码、发布哈希、运行时下载和原生依赖。两者本轮均未安装运行。第三方 NapCat 镜像或 icqq 不透明核心二进制也未安装。 [GitHub 安全公告](https://github.com/advisories/GHSA-hwvp-2633-86vg) · [新 NTQQ 插件源码入口](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol) · [NTQQ 版本元数据](https://registry.npmjs.org/@luckylillia-dev%2Fplugin-nt-protocol/1.0.5) · [OneBot 版本元数据](https://registry.npmjs.org/@luckylillia-dev%2Fplugin-onebot11/1.0.4)

## 实测证据与推荐

本机 macOS 26.6.2（25G83）arm64，QQ 7.0.0（52194），客户端为 arm64/x86_64 Universal。Docker Desktop 4.97.0、引擎 29.9.2、`desktop-linux` 返回 `linux/aarch64`。使用本机已有 Docker 官方 Redis 镜像执行无联网、只读的 `/bin/uname -sm`，实测输出 `Linux aarch64`。这证明 Apple Silicon 上的 Linux 容器宿主可用。没有启动任何 QQ 网关，未进行独立账号登录、普通好友收发、重启恢复或云服务器实机测试。

在现有候选中，OneBot 11 是推荐的接入边界。NapCatQQ 仅作历史基线。平台允许且插件供应链可复核后，优先选择 LuckyLilliaBot v9 的普通 NTQQ 路径做受控试验；Linux ARM64 可作为 Mac 容器起步环境，随后复验目标 Linux 云主机。若其来源或兼容性仍无法复核，暂停真实账号接入，保留 OneBot 设计等待有可验来源的实现。后续改动限于 `src/bigfatfish/channels/onebot.py`、少量设置与启动接线、回归测试。验收步骤见 [渠道可行性](channel-feasibility.md)。
