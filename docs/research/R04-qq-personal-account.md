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

## 第二轮 · Linux ARM64 发行件、认证链和备用路线

基线 `59b0ca0`，核查于 2026-12-01（北京时间）。下列二进制均为下载校验和静态读取。实际执行的程序只包括公开文件解析工具，以及无网络的 Docker 官方基础镜像。

### LLBot v9.0.8 与 NTQQ 1.0.5

| 证据 | 本轮实测 |
| --- | --- |
| Linux ARM64 CLI | 3,285,013 字节。SHA-256 `b34fce2fc79633e9b5d5a6668fb37a2ea1658097ae8f4d806150e05c75de4d2a` 与 GitHub 一致。启动器为 aarch64 ELF，动态加载器为 `/lib/ld-linux-aarch64.so.1`，版本化依赖最高 GLIBC 2.34。ZIP 共 397 个条目，未附 NTQQ 或 PMHQ。 |
| NTQQ npm 包 | 复用本地缓存的 127,677,844 字节固定包并按本轮 npm 官方 metadata 重算 SHA-512，结果相符。包内 Linux ARM64 有 glibc 和 musl 两套 `LuckyLillia.NTQQ.node`、`libpmhq.so`。glibc 两件的 ELF 动态版本表上限为 GLIBC 2.30 并依赖 `libstdc++.so.6`。musl 的两件另依赖各自的 `liblucky_vmp_*.so`，同时声明 `libc.musl-aarch64.so.1` 和 `libc.so.6`。因此不能只凭目录名承诺纯 Alpine 可用。 |
| Docker 安装器 | SHA-256 `4c7f1567ac7557565b8c7fe492247b28aa4c42b36c34d1f8cd63ad4efcf34dd7` 与 GitHub 一致。模板会将管理和协议端口映射到宿主全部地址，用可变标签或镜像源获取容器，启动时让宿主解析未锁版本的插件。脚本写入 WebUI 密码和第三方 Auth Token 后把目录及文件递归放宽至 0777。原样使用会扩大凭证暴露面。 |
| Docker 宿主 | 在本机原先已核验的 Docker 官方 Node 镜像中，以 Linux ARM64、只读、无网络、无宿主挂载、非 root、移除能力运行环境检查。实际为 Node 24.22.3、N-API 10、glibc 2.36，标准 aarch64 加载器存在。该结果验证启动器的基础 ABI 条件。原生插件加载、QQ 客户端桥接和授权未实跑。 |

[LLBot 固定发行与摘要](https://api.github.com/repos/LuckyLilliaDev/LuckyLilliaBot/releases/tags/v9.0.8) · [官方 Docker 安装器源码](https://github.com/LuckyLilliaDev/LuckyLilliaBot/blob/v9.0.8/script/install-llbot-docker.sh) · [NTQQ npm 1.0.5 元数据](https://registry.npmjs.org/@luckylillia-dev%2Fplugin-nt-protocol/1.0.5)

**普通号认证数据流复核。** 以 npm 发布证明指向的源码提交 `8a06b90e81357214e31d8b77f91431b51cde3b85` 为依据。

- WebUI 指向项目的非腾讯认证页。第三方 Auth Token 可存入本地专用文件，JS 把 Auth Token 和 CDN 选择交给原生 addon 验证。直连和原生客户端桥接都调用原生层的 Token 路径。这个 Token 与 QQ 会话和 OneBot Bearer Token 分属不同用途。 [认证入口](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/blob/8a06b90e81357214e31d8b77f91431b51cde3b85/src/support/utils/environment.ts) · [原生客户端桥接](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/blob/8a06b90e81357214e31d8b77f91431b51cde3b85/src/qqProtocol/nativeQQ.ts)
- 直连签名把协议命令、包体、序列号、设备 GUID／标识、协议版本、QQ 号和协议 Token 等传给原生 addon。Linux 方法还存在一个经 manager 获取签名 Token 的分支。静态 JS 可确认进原生层的字段。具体请求的网络接收者、字段保留和原生层是否额外外发尚无独立证据。开启调试时该路径具备输出部分协议包体和 Token 的日志代码。 [签名调用源码](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/blob/8a06b90e81357214e31d8b77f91431b51cde3b85/src/qqProtocol/direct-lib/sign.ts)
- 移动直连的验证码分支可把原验证 URL 转交 LuckyLillia 的非腾讯 relay，并轮询返回的验证结果（含 ticket 和随机串）。这条路径与浏览器直接加载腾讯验证码 SDK 分开。未访问该 relay、未发送账号或票据。现有证据不够判断真实使用中是否触发该分支，也不够判断 QQ 密码或会话是否离开本机。 [移动验证源码](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/blob/8a06b90e81357214e31d8b77f91431b51cde3b85/src/qqProtocol/direct-lib/mobile/ntlogin.ts)

### 首选及备选的可部署条件

| 路线 | 运行条件与优先级 | 阻塞、风险和用户操作 |
| --- | --- | --- |
| LLBot macOS 原生 | Mac M3 和官方 QQ 7.0.0（52194）架构匹配。可减少容器层；原生桥接和协议直连都涉及额外原生件。 | Mac 启动器 ad hoc 签名且上游启动脚本清除隔离属性。需确认常规系统保护下可运行、PMHQ 和 addon 来源／编译映射可查、出站认证流透明，且取得适用平台许可。届时作者仅对隔离小号完成正常扫码，好友申请在官方客户端人工接受。 |
| LLBot Docker Linux ARM64 | 若普通号准入通过，优先选固定 glibc ARM64 运行环境，降低其对 Mac 主日常 QQ 环境的接触。需要核验固定镜像摘要、插件版本和原生库；单独卷、最小权限、只对本机发布所需端口。原生桥接分支另需要包含官方 QQ 的对应镜像。 | 发行件符合架构，容器无法解决原生库和外部第三方服务可见性，也不改变普通号的账号限制。上游安装器的权限、镜像及监听设置不符合试验要求。通过组件及平台审查后，作者用普通小号扫码；两位好友各自在手机确认收件。 |
| Lagrange V2 / Milky | 固定源码 `e1bd4baa16fa86ef000154e3eecb7816a29b63a7` 的 Milky 是 .NET 10 Native AOT；CI 核查只有 macOS ARM64、Linux x64、Windows x64。最新列表只有旧 nightly，未见 V2 Milky Linux ARM64 发行。 | 需要项目许可证明确、维护者的可信平台产物或可审查的 ARM64 构建，以及可信签名服务。签名客户端会发送 QQ 号、设备 GUID、QUA、命令、序列及编码后的包体。扫码与账号限制独立核查；协议为 Milky，需单独探针，不能直接使用 OneBot 脚本。 |
| acidify / Yogurt | acidify 已更新至 1.7.2，下载源码提交 `1684233fe295828757ab1e55325ae3e5151360cf`。Yogurt build 263 同时有 Mac ARM64、Linux ARM64 和 JVM 包。下载的两份 ARM64 ZIP 均匹配上游公布 SHA-256；实际 Mac Mach-O 最低 macOS 12.0，ad hoc 签名；Linux ELF 最高 GLIBC 2.25，另需运行库如 `libcrypt.so.1` 和 `libz.so.1`。公开 JVM JAR 也与上游摘要相符，入口及 Yogurt 类的 class major 为 69，需要 Java 25 或更高。当前 Mac 只发现 OpenJDK 21。上游构建同样使用 JDK 25。 | 源码可审查范围较广，是优于 Lagrange 的备用调查路线。仍需核实可信签名服务和发行件来源证明。PC 扫码路径也会把账号、设备和待签包体等材料交给配置的签名服务。1.7.2 Wrapper 仍为 9.6.1 且未配置下载 SHA；源码构建前需就已知公告处理构建链。采用 PC 正常扫码、专用会话目录；账号风险和 Milky 探针要求仍存在。 |
| QQ 官方机器人 | 当前有官方 C2C API 和消息列表入口。使用独立 AppID 和沙箱。 | 使用者需在开放平台确认自己的账号、应用类型是否开放 C2C 与沙箱成员配置；开发者证件及密钥由本人处理。好友可用范围、生产审核和入口按实际权限验收。属于官方机器人身份，普通 QQ 号的目标另行记录。 |

[固定 Lagrange.Milky 源码](https://github.com/LagrangeDev/Lagrange.Core/tree/e1bd4baa16fa86ef000154e3eecb7816a29b63a7/Lagrange.Milky) · [固定构建工作流](https://github.com/LagrangeDev/Lagrange.Core/blob/e1bd4baa16fa86ef000154e3eecb7816a29b63a7/.github/workflows/milky-build.yaml) · [HTTP signer](https://github.com/LagrangeDev/Lagrange.Core/blob/e1bd4baa16fa86ef000154e3eecb7816a29b63a7/Lagrange.Milky/Signing/HttpSigner.cs) · [acidify 1.7.2](https://github.com/LagrangeDev/acidify/releases/tag/v1.7.2) · [Yogurt build 263 发行件摘要](https://github.com/SaltifyDev/yogurt-releases/releases/expanded_assets/v0.1.0-dev.263) · [Yogurt 签名条件](https://github.com/LagrangeDev/acidify/blob/v1.7.2/acidify-docs/content/docs/yogurt/signing.mdx) · [Gradle 公告](https://github.com/gradle/gradle/security/advisories/GHSA-pcp8-98xm-c6pr)

**实号结论。** 本轮未得到适用的第三方普通号接入许可，也没有补齐三个协议端各自的运行件或签名信任链。未部署网关，未申请作者扫码，真实双向 0/2。原 OneBot 探针保持原样。条件满足后优先在隔离的 Linux ARM64 环境验证 LLBot 和两位好友。可立即准备的设计是 [官方 QQ 沙箱验收](../validation/D04-official-qq-sandbox.md)，它独立于既有微信服务。

## 第三轮 · 普通号实测的剩余条件

基线 `5357739`，核查时间 2026-12-01（北京时间）。产品目标仍为一个可按普通好友机制添加的独立 QQ 号。官方机器人保留为备选。

### LLBot：镜像可固定，原生组件仍缺可审查构建链

- Docker Hub 的 `linyuchen/llbot:9.0.8` 提供 Linux ARM64，平台摘要为 `sha256:11b0eab4fd2775fc114a89a03972020b45cdaebddb13c21d67785d5a59ae3b54`。核对关联的 SLSA v1 记录、记录哈希及其 subject，subject 对应这一摘要，BuildKit 记录 Dockerfile 和固定的 ARM64 `node:24-alpine` 基础镜像。配置显示容器默认 root。从构建历史未看到安装 `gcompat`；此记录无法判断入口是否动态加载兼容层。此前通过检查的是 Debian glibc 环境，不能据此判定官方 Alpine 镜像里的 musl 原生组件可加载。本轮未拉取或启动 LLBot 网关。 [Docker Hub 发行清单](https://hub.docker.com/r/linyuchen/llbot/tags)
- 对 NTQQ 插件 1.0.5 的发布来源提交和 npm 成品逐项比对。Linux ARM64 glibc、musl 和 macOS ARM64 三组共 11 个原生文件或构建清单的 SHA-256 全部一致。该提交的 TypeScript 构建脚本在打包时读取已有的 `native/production` 并校验清单；公开工作流没有从源码编译 addon、PMHQ 或 musl 保护库。构建清单给出了目标与构建编号，未找到能独立重建这些原生依赖的源码和工具链。镜像证明与 npm 证明都能追溯包装层，其范围不包括这些预置文件的原始编译。 [固定构建脚本](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/blob/8a06b90e81357214e31d8b77f91431b51cde3b85/scripts/build.mjs) · [固定发布工作流](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/blob/8a06b90e81357214e31d8b77f91431b51cde3b85/.github/workflows/publish.yml)

进入实号前，需要发布方提供能对应上述原生文件的构建来源、维护或安全更新路径，以及登录时原生层的出站接收方和字段说明。符合这些条件后，先封闭验证固定镜像、插件及对应 ABI 的加载。优先使用隔离 Linux ARM64，显式限制用户、凭证卷和监听。LLBot 实际通路走 OneBot 11，继续使用既有探针。

### acidify / Yogurt：Linux 可启动，缺许可明确的签名服务

- GitHub Actions 的 build 263 和 264 分别关联 acidify `1684233fe295828757ab1e55325ae3e5151360cf`（1.7.2）及 `20b7f21d5854cb7fd56c2a0bbc14a2cdd0219f61`（1.7.3）。build 264 于北京时间 12 月 1 日 17:11 发布。实际下载的 Linux ARM64 ZIP 为 10,442,058 字节，SHA-256 `dc8eea5372cac70b5da8b1b23a90830e883510c8feceea73303038f0b8f51135` 匹配发行清单。固定源码 Wrapper 仍为 Gradle 9.6.1，未配置分发摘要。可审查的后续源码构建路径是固定该提交，在独立构建环境使用 JDK 25，并验证采用 Gradle 9.9.1 或维护方提供的修复版后能构建，固定并核验分发 SHA-256 和依赖。此路径尚未独立编译。 [build 264 发布](https://github.com/SaltifyDev/yogurt-releases/releases/tag/v0.1.0-dev.264) · [上游 CI](https://github.com/LagrangeDev/acidify/actions/runs/46612523855) · [固定 Wrapper](https://github.com/LagrangeDev/acidify/blob/20b7f21d5854cb7fd56c2a0bbc14a2cdd0219f61/gradle/wrapper/gradle-wrapper.properties) · [Gradle 维护方公告](https://github.com/gradle/gradle/security/advisories/GHSA-pcp8-98xm-c6pr)
- **实际离线启动**。在 Docker 官方 Debian ARM64 基础镜像中，以非 root、无网络、只读根、临时工作目录和唯一二进制只读挂载运行 build 264。主目录、微信目录、生产 SQLite、实际 QQ 号、密钥与签名 Token 均未提供。程序能生成默认配置。首次标准输入直接结束时停在初始化提示，在同条件下为提示正常输入回车后，程序明确报 `未配置 signApiUrl` 并以状态码 1 退出，未进入登录。运行时验证达到程序检查配置的阶段。
- PC 正常扫码仍需要签名服务。固定源码会把配置的 QQ 号、当前设备 GUID、命令、序列号和待签包体传给所配置的服务，并在有配置时使用签名 Bearer Token。项目只公布接口规范。未查到兼容、可由项目审查且有适用平台许可的签名服务，也未向第三方发送探测请求或真实数据。需要签名服务提供者说明运营方、适用授权、记录保留、外发和撤销方式。Yogurt 服务协议为 Milky，若它先获得准入，需用相应的真实 Milky 检验，现有 OneBot 探针只能检验 LLBot 路径。 [固定签名客户端](https://github.com/LagrangeDev/acidify/blob/20b7f21d5854cb7fd56c2a0bbc14a2cdd0219f61/acidify-core/src/commonMain/kotlin/org/ntqqrev/acidify/common/LagrangeUrlSignProvider.kt) · [Yogurt 签名 API 说明](https://acidify.ntqqrev.org/docs/yogurt/signing)

### 分开核对的四项风险

| 项目 | 当前证据和继续条件 |
| --- | --- |
| 宿主机 | 断网试验验证单个 ARM64 工件可在非 root 隔离容器运行。实号环境仍需独立数据卷、最小权限、实测本机监听、明确出站范围，并隔离个人文件与生产数据。 |
| 供应链 | LLBot 需补原生构建及接收方证据。Yogurt 发布与公开 CI 已关联，需修复或换用已修复构建链并核验签名服务。 |
| 账号 | 只用独立小号、由作者正常扫码并人工通过验证。风险提示、授权失效或验证失败须记录并停止当次尝试。两位好友分别手机验证。 |
| 平台许可 | QQ 软件许可及服务协议第 8.2.3 节涉及非人工发送和非正常登录。没有取得腾讯对上述任一接入方式的适用许可。应向腾讯核对普通小号、正常人工扫码、两位已同意好友进行低频被动私聊是否有允许的接入方式及限制。主动聊天需另核允许范围。账号所有权和隔离环境无法提供该项许可。 [QQ 软件许可及服务协议](https://private-70457.njc.vod.tencent-cloud.com/902a63d1-8683-11f0-b83f-f69ce6aefb15) |

**验收结果为 0/2。** 待平台明示许可和候选的组件条件均满足，再由作者登录独立 QQ 小号，并让两位好友通过普通 QQ 好友机制添加同一账号。以两部手机各自收到正确挑战回复且路由互相隔离作为进入正式适配器的门槛。正式适配才会接入现有 TAFFY、VERA、Default 和隔离长期记忆。
