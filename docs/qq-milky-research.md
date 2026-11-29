# 普通 QQ 账号与 Milky 第三轮审阅

核查日期为 2026-11-29（北京时间）。本轮静态审阅了 acidify v1.7.0 源码归档、Lagrange.Core 主分支、LuckyLillia 固定 npm 发布包与发布流水线。Mac ARM64 和 Linux ARM64 的宿主证据见 [上一轮供应链审阅](qq-gateway-security-review.md)。

## 选择

| 方案 | 接口与维护 | 发布和部署 | 当前判定 |
| --- | --- | --- | --- |
| **acidify / Yogurt** | acidify v1.7.0，GPL-3.0。Kotlin 多平台的 NTQQ 核心依赖与框架响应可由源码核查。Yogurt 是同一树内的可运行产品，使用 `acidify-milky` 发布 Milky 接口。公开最新安装包是 v0.1.0-dev.259，仍处于开发版。 | CI 有 macOS ARM64、Linux ARM64、Linux x64 原生目标与 JVM 包。GitHub 为两种 ARM64 发行件列出 SHA-256。已核对官方发行清单和摘要，发行件的本地全包摘要、独立重建和候选运行兼容性仍待验证。 | **优先核查方案。** 选择 PC 扫码路径作为未来受控试验；签名服务和平台授权未明确，暂无实号准入。 |
| **Lagrange.Milky** | Lagrange.Core V2 是独立 .NET/C# 栈，历史 `LagrangeV2` 开发仓库已归档，V2 产品代码位于 Core 主分支。OneBot 11 V1 不再维护，Milky 有真实私聊实现。主分支源码归档未见可核验的根许可证，不能推定沿用旧版条款。 | 项目是 .NET 10 Native AOT，公开的 Milky CI 矩阵编译 Windows x64、macOS ARM64、Linux x64。NativeAPI 的 Linux ARM64 构建属于不同产物，不能证明 Milky Linux ARM64 已发布。 | **备用核查方案。** 先确认授权条款、签名服务可信度和 Linux ARM64 自构建可用性。 |
| **LuckyLilliaBot v9** | v9.0.6 持续维护，Node.js ≥24。分离的 NTQQ 与 OneBot 11 插件，另有 Milky 插件。宿主与插件采用 GPL-2.0；原生依赖的许可与来源须单独判断。 | npm 精确包有发布签名及来源证明，包含 macOS ARM64 与 Linux ARM64 原生件。已验证 npm 签名检查和包摘要；尚未独立重建原生件并复核内嵌库数据流。 | 保留为条件性第三方案。只有原生件和非腾讯服务可审计后，才重新评估。 |

[acidify 版本](https://github.com/LagrangeDev/acidify/releases/tag/v1.7.0) · [Yogurt 发布](https://github.com/SaltifyDev/yogurt-releases/releases/tag/v0.1.0-dev.259) · [ARM64 发行摘要](https://github.com/SaltifyDev/yogurt-releases/releases/expanded_assets/v0.1.0-dev.259) · [Yogurt CI](https://raw.githubusercontent.com/LagrangeDev/acidify/v1.7.0/.github/workflows/build-yogurt.yml) · [Lagrange V2 文档](https://lagrangedev.github.io/Lagrange.Doc/v2/) · [Lagrange.Milky 源码](https://github.com/LagrangeDev/Lagrange.Core/tree/master/Lagrange.Milky) · [Milky 构建矩阵](https://github.com/LagrangeDev/Lagrange.Core/blob/master/.github/workflows/milky-build.yaml)

## acidify / Yogurt 帐号、数据和构建

- PC 路径从手机 QQ 扫码，`Initialization.kt` 载入本机 JSON 会话存储。Android 路径允许把账号密码写入配置，并将相关材料保存在独立 Android 会话 JSON，因此不选作首轮路线。
- Yogurt 要求外部签名服务。以 PC 路径为例，外部服务能够收到 QQ 号、设备标识、请求类型和待签的数据体，配置的签名认证凭证作为独立令牌发送。无法据开源代码判断运营该服务的主体如何保留或读取这些数据。Android 流程另有外部验证码交互页面，本轮未打开或使用。Milky 面向本项目的 access token 与 QQ 会话凭证分开管理。媒体资源下载和回调目标也扩大网络边界，初始试验限定文本服务。
- v1.7.0 目录使用 Maven Central、Gradle Wrapper 9.6.1，未发现 Wrapper 分发包摘要以及项目级 Gradle 依赖锁或校验清单。关键版本包括 Kotlin 2.4.10、Ktor 3.5.2、QuickJS 绑定和独立 codec。固定的 9.6.1 落在 Gradle 守护进程安全公告的受影响范围，公开修复版本为 9.9.1 或 8.14.7。未在有生产密钥的宿主运行上游构建链。建议在无生产密钥的隔离环境校验 Wrapper、固定补丁版本和依赖摘要，再验证对应发行文件。
- 源码的私聊发送转换进入核心私聊消息服务。Milky 事件包含外层 `self_id`，私聊消息区分 `friend`，提供 `peer_id`、`sender_id` 和 `message_seq`。后续适配器可核对消息归属、阻断自发/群聊/临时消息，使用 `self_id + peer_id + message_seq` 去重，调用原会话的私聊发送接口。默认本机监听可加 bearer token；WebSocket 断线后需再次确认登录身份。
- Lagrange.Milky 的 `HttpSigner` 也会向配置的签名服务发送账号、设备及数据包材料。当前分支具有私聊事件和私聊发送处理器，但其功能表的部分好友申请接口仍缺；好友验收应由用户在 QQ 官方客户端人工完成。Linux ARM64 需要单独验证项目本身，不能用其他 Core 产物代替。

[Yogurt 源码](https://github.com/LagrangeDev/acidify/tree/v1.7.0/yogurt) · [签名服务文档](https://github.com/LagrangeDev/acidify/blob/v1.7.0/acidify-docs/content/docs/yogurt/signing.mdx) · [依赖目录](https://raw.githubusercontent.com/LagrangeDev/acidify/v1.7.0/gradle/libs.versions.toml) · [Gradle 安全公告](https://github.com/gradle/gradle/security/advisories/GHSA-pcp8-98xm-c6pr) · [Milky 事件](https://milky.ntqqrev.org/struct/Event) · [Milky 通信](https://milky.ntqqrev.org/guide/communication) · [Milky 消息 API](https://milky.ntqqrev.org/api/message) · [Lagrange 签名客户端](https://github.com/LagrangeDev/Lagrange.Core/blob/master/Lagrange.Milky/Signing/HttpSigner.cs)

## LuckyLillia 剩余供应链证据

- 读取 NTQQ 1.0.5 固定提交的 GitHub 发布工作流，可核对声明的原生构建步骤、打包完整性校验和 npm trusted publishing。用 npm 11.20.0 针对两个固定插件及解析出的依赖执行 `npm audit signatures`，结果为 0 缺失、0 无效。两份包的 SHA-512 和发布证明主体也相符。这些证据不证明 PMHQ 或其他内嵌原生组件可独立重建。
- 正式 PMHQ 上游于 2026-11-10 归档，公开仓库主要是配置、部署资料与发行物。NTQQ 成品含 ARM64 Node addon、PMHQ 库及 Linux 发行件中的额外运行库；Mac 文件的 ad hoc 签名无 Team ID。发布证明追溯到工作流，尚未建立 PMHQ 和全部内嵌运行库的逐件源码复现、独立哈希和签发身份链。没有加载或运行它们。
- 发行 JS 确认非腾讯认证页用于签名体系的独立 Auth Token。原生组件参与 token 核验和连接；移动登录路径还会把目标 QQ 号关联到第三方签名体系。JS 另有转交验证码链接的远端页面及结果轮询。可以证明这些数据流和本地临时登录票据的使用；不据此断言 QQ 密码被第三方收取，也无法仅靠 JS 排除原生层读取或外发。CLI、市场、部署脚本具有运行时下载路径，各组件必须固定地址、版本、摘要并约束外连后再评估。
- 旧 `@luckylillia/plugin-nt-protocol` 仍受既有安全公告约束。上述签名验证针对新 `@luckylillia-dev`，依赖匹配不解决原生件不透明或底层 PMHQ 停止维护。

[固定 NTQQ 发布工作流](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/blob/8a06b90e81357214e31d8b77f91431b51cde3b85/.github/workflows/publish.yml) · [npm 签名文档](https://docs.npmjs.com/verifying-registry-signatures/) · [PMHQ](https://github.com/linyuchen/PMHQ) · [旧包安全公告](https://github.com/advisories/GHSA-hwvp-2633-86vg)

## 实号门槛

本轮未执行 QQ 登录、加载任何候选网关或使用来源未明确的签名/认证服务。确认适用的腾讯平台许可、组件可信来源与外部数据流后，才可由用户本人在隔离账号和环境扫码，并由两个好友人工添加后做私聊路由测试。此前无实际 QQ 账号可用性结论。 [腾讯 QQ 服务协议](https://private-70457.njc.vod.tencent-cloud.com/902a63d1-8683-11f0-b83f-f69ce6aefb15)
