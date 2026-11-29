# 普通 QQ 接入第二轮供应链审阅

核查日期 2026-11-29（北京时间）。本轮针对新增的供应链、环境和继任方案证据。基础好友机制、事件契约和腾讯协议条文见 [QQ 专项调研](qq-research.md)。最新签名验证、NTQQ 数据流及 Milky 选型见 [第三轮调研](qq-milky-research.md)，下方保留第二轮时点的结论。

## LuckyLilliaBot v9 与发布物

| 组件 | 固定版本 | 本轮证据 |
| --- | --- | --- |
| LuckyLilliaBot | v9.0.6，GitHub 标签 `e10ba3e` | 官方 Release 仍活跃。项目 GPL-2.0，宿主使用 Node.js ≥24。同一厂牌有原生客户端桥接、直连和官方 Bot 路径。普通 QQ 号依赖独立 NTQQ 插件，另启用 OneBot 11 插件。旧文档可能仍引用旧 npm scope，当前上游 Docker 编排使用 `@luckylillia-dev`。 |
| NTQQ 插件 | `@luckylillia-dev/plugin-nt-protocol@1.0.5` | npm 下载的 SHA-512 与注册表一致。发布证明中的主体摘要也匹配，注明 GitHub 标签 v1.0.5 及提交 `8a06b90e81357214e31d8b77f91431b51cde3b85`。包中包含原生 Node addon 与 PMHQ 库。 |
| OneBot 11 插件 | `@luckylillia-dev/plugin-onebot11@1.0.4` | npm 下载的 SHA-512 与注册表、发布证明主体一致。声明的 GitHub 提交为 `e2b5d593071ab93a6e0a9494306f63b1ace5202d`。发行包中未见独立原生文件。静态检查见 HTTP、WS、token 检查和心跳逻辑。宿主插件声明和 peer 版本范围不能替代部署时锁定。 |
| PMHQ 参考上游 | v9.0.6 | 2026-11-10 已归档。独立 Release 有 Windows x64、Linux x64、Linux ARM64；其公开仓库以配置、容器编排和发布物为主。此清单与 NTQQ npm 包内实际包括的 Mac ARM64 库须分别判断。 |

[NapCat 与 QQ 基础调研](qq-research.md) · [LLBot 官方 Release](https://github.com/LuckyLilliaDev/LuckyLilliaBot/releases/tag/v9.0.6) · [Docker 插件编排](https://github.com/LuckyLilliaDev/LuckyLilliaBot/blob/v9.0.6/script/install-llbot-docker.sh) · [NTQQ npm 元数据](https://registry.npmjs.org/@luckylillia-dev%2Fplugin-nt-protocol/1.0.5) · [NTQQ 固定提交](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/tree/8a06b90e81357214e31d8b77f91431b51cde3b85) · [OneBot npm 元数据](https://registry.npmjs.org/@luckylillia-dev%2Fplugin-onebot11/1.0.4) · [OneBot 固定提交](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-onebot11/tree/e2b5d593071ab93a6e0a9494306f63b1ace5202d) · [PMHQ 仓库](https://github.com/linyuchen/PMHQ)

- 两个 npm 包均显示注册表签名和 SLSA 发布证明。审阅验证了字节摘要并读取证明所声明的构建来源。Sigstore 签名身份和透明日志未独立验证，原生二进制也未从可审查源码重建。npm 包完整性只能说明取得的文件与注册表声明一致。
- 用精确版本生成隔离依赖锁，禁用脚本并限定 npm 官方注册表。该快照共 68 项依赖，`npm audit --omit=dev` 响应为 0 条已知漏洞。NTQQ 的直接依赖包括 Cordis 数据库、SQLite、`fast-xml-parser`、`file-type` 和 Hono。OneBot 直接依赖是 Hono、`@hono/node-server`、`ws` 和 `sift` 等。公告结果不覆盖包内本机二进制及运行时下载。
- 对原生文件只运行架构和签名元数据检查。Mac 版 addon 与 PMHQ dylib 都是 arm64 Mach-O，签名为 ad hoc，未提供 Team ID。Linux ARM64 版包含 glibc 和 musl 的 ELF addon，并随包带有 PMHQ 库和部分保护过的运行件。原生文件来源、编译映射、运行时下载及可审查性仍然不足。直连模式的打包 JS 出现非腾讯服务的认证相关主机，账号数据流尚未审计完。客户端原生桥接与直连各有独立的准入风险。
- 旧 `@luckylillia/plugin-nt-protocol` 1.0.0 和 1.0.1 受 GHSA-hwvp-2633-86vg 影响。上述已审阅版本使用不同的 `@luckylillia-dev` scope。旧版本和原生组件均未在本机安装或加载。 [GitHub 安全公告](https://github.com/advisories/GHSA-hwvp-2633-86vg)

## 扩大候选范围

| 候选 | 维护、许可和接口 | 运行环境及判断 |
| --- | --- | --- |
| Lagrange.Core V2 / Lagrange.Milky | Core 主分支最近 push 2026-11-17，独立 LagrangeV2 仓库已归档。V2 使用 Milky，官方文档明确旧 V1 OneBot 11 已停止维护。V2 主分支未核实到明确的通用 SPDX 许可文件。 | .NET/C#。上游 CI 可见 macOS ARM64 构建产物，下载说明主要列 Windows/Linux x64。Linux ARM64 发布件和对应运行结果仍待核验。不作为 OneBot 11 直接替代。 |
| acidify / Yogurt | acidify GPL-3.0，v1.7.0，最新源码推送 2026-11-25。Yogurt 发布 v0.1.0-dev.259。PC/Android NTQQ 的 Kotlin 多平台实现，公开网关接口为 Milky。 | 上游文档明确 macOS ARM64、Linux x64/ARM64 以及 JVM 路径。源可审查度较高，仍需核查协议登录依赖、许可证义务以及部署发布来源。仅为可接受 Milky 时的备用调研对象。 |
| lagrange-python | v0.1.8，2026-06-06（北京时间）。LGPL-2.1。默认分支名为 `broken`，最近公开推送是 2026-08-22。 | Python NTQQ 库，发布有通用 wheel。未发现可直接替代的 OneBot 11 服务及当前实号兼容证据。 |
| SnowLuma / SnowCatQQ | SnowLuma 上游公开地址返回 404。社区续作 SnowCatQQ GitHub API 标记归档，仓库显示 2026-11-16 归档。最新 Release 元数据为 v6.0.0，无发行资产。源码许可文本保留 NapCat 有限再分发和非商用限制。 | 静态宣称兼容 OneBot 11，未能建立可审阅、持续维护的分发链。第三方下载镜像只能当历史材料。 |

[Lagrange V2 文档](https://lagrangedev.github.io/Lagrange.Doc/v2/) · [Lagrange.Core](https://github.com/LagrangeDev/Lagrange.Core) · [Lagrange 构建记录](https://github.com/LagrangeDev/Lagrange.Core/actions/runs/29240218457) · [acidify v1.7.0](https://github.com/LagrangeDev/acidify/releases/tag/v1.7.0) · [acidify 平台支持](https://github.com/LagrangeDev/acidify#支持平台) · [Yogurt 发布](https://github.com/SaltifyDev/yogurt-releases/releases/tag/v0.1.0-dev.259) · [lagrange-python](https://github.com/LagrangeDev/lagrange-python) · [SnowCatQQ 归档](https://github.com/DandanLLab/SnowCatQQ) · [NapCat 上游结束公告](https://github.com/NapNeko/NapCatQQ/commit/105f38e)

## 环境证据及推荐

本机实跑 Node `darwin/arm64 v26.12.1`。从 Docker 官方 `node:24-bookworm-slim` 清单确认 Linux ARM64 摘要后，以该固定摘要在无网络、只读容器中实跑，得到 `linux/arm64 v24.22.3`。Docker Desktop 服务器报告 Linux aarch64。候选包的 Mach-O/ELF 架构与这些运行环境相符；未加载任何 QQ 发行件，ABI、登录和真实收发尚未运行验证。 [Docker 官方 Node 镜像](https://hub.docker.com/_/node)

- **首选后续核查**仍是 LuckyLilliaBot v9 与隔离的 OneBot 11 适配器。继续验证固定版本的可信签名、原生件可复现来源及出站数据流。平台允许后，才从隔离环境验证普通号和两位普通好友，不将 QQ Key 或会话带入项目。
- **备用**为 acidify/Yogurt 的 Milky 路径。如果用户接受增加协议适配器，再审查并验证其发行物。目前没有达到实号试验门槛的 NapCat 继任方案，也未选择生产网关。
- **阻塞**是平台许可、运行件信任和真实客户端验收。腾讯 QQ 协议仍对非人工发送、非正常登录及未授权读取设限。用户持有自己的普通 QQ 号不提供这项平台许可。未登录、未扫码、未与真实 QQ 好友收发。 [QQ 服务协议](https://private-70457.njc.vod.tencent-cloud.com/902a63d1-8683-11f0-b83f-f69ce6aefb15)
