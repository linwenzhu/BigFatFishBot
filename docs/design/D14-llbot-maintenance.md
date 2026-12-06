# D14 LLBot 网关维护设计

2026-12-05。适用于 `bff-qq-v2-llbot-trial` 这一套 QQ 协议端：LLBot 9.0.8 容器 + 宿主 bind mount 数据目录 + 官方协议插件。统一 Core、微信 Adapter 与 QQ Adapter 不在此范围。

## 1. 部署形态

| 组成 | 位置 | 备注 |
| --- | --- | --- |
| 容器 | `bff-qq-v2-llbot-trial`，镜像 `linyuchen/llbot@sha256:11b0eab4…` | LLBot 9.0.8，linux/arm64，由上游 Dockerfile 在构建期从 GitHub release 下载对应版本 |
| 数据挂载 | 宿主私有目录 → `/app/llbot/data` | 实例、插件、插件数据、日志、签名令牌、存档会话全在这里 |
| 管理器 | 容器入口 `/startup.sh` → `llbot.js` | 由入口参数决定主实例 |
| OneBot 11 | 容器内 `0.0.0.0:3001` → 宿主 `127.0.0.1:33001` | 正向 WS，token 鉴权 |
| WebUI | 容器内 `3080` → 宿主 `127.0.0.1:33080` | 全部实例共用，按实例路由 |

宿主机上的固定约束（与 ARM64 原生模块的既有修复绑定，不得省略）：

- `TMPDIR=/run/llbot-native`，该目录专用 tmpfs，`exec`、`nosuid`、`nodev`、0700、UID 501/GID 20；`/tmp` 保持 `noexec`。
- 容器非 root（`501:20`）、根文件系统只读、`cap-drop ALL`、`no-new-privileges`。
- 原生模块加载时会把 `.node` 复制到 `TMPDIR` 再加载；`/tmp` 不可执行正是此前加载失败的原因。

## 2. 版本清单与升级边界

QQ 链路实际由三层版本共同决定，排障时必须分别记录：

| 层 | 当前 | 升级渠道 |
| --- | --- | --- |
| LLBot 本体 | 9.0.8 | 镜像 digest（当前固定）或 WebUI 更新 |
| 协议插件 `@luckylillia-dev/plugin-nt-protocol` | 1.0.6 | 插件市场 / 官方 release 包本地覆盖 |
| OneBot 适配插件 `@luckylillia-dev/plugin-onebot11` | 1.0.4 | 同上 |

签名、扫码、快速登录全部在**协议插件**里，不在 LLBot 本体。2026-11-29 至 2026-12-05 的 9.0.9–9.0.12 只改插件市场、Satori、WebUI 与更新器，升级本体不能修复签名问题；反过来，替换插件不需要重建容器。

版本组合规则：

- 1.0.x 协议插件与 9.0.8 兼容（同一份 `peerDependencies: @luckylillia-dev/plugin-sdk ^1.0.1`，原生包随插件整包分发）。
- 1.1.x 协议插件把原生二进制拆成平台包，依赖 9.0.10+ 的依赖解析；未升级本体时不要直接跳到 1.1.x。
- 镜像与插件包都按摘要固定；`main` 分支和 `latest` 标签不用于生产。

## 3. 实例模型

一个容器只允许运行**一个**会登录 QQ 的实例。

- 主实例由容器入口参数决定：`--instance bff-qq-trial`。
- 管理器还会按 `<data>/manager.json` 的 `instances.<name>.autostart` 追加启动实例。事故前 `default` 处于 `autostart=true`，于是同时存在 `bff-qq-trial`（带 uin、有存档会话）与 `default`（无 uin、反复申请二维码）两个 core 进程。
- 两实例共用同一 auth token、同一 machine guid，OneBot 配置都指向 3001；既浪费签名配额，也让日志和故障现象互相干扰。

现行配置：`defaultInstance = bff-qq-trial`，`instances.default.autostart = false`，实例目录保留未删。新增实例前先确认它不会与生产实例共用 QQ 号或 3001 端口。

## 4. 签名服务与授权

- 签名服务：`api-auth.luckylillia.com`（`cdn=cf`，默认）与 `llbot-api-auth.wumiao.wang`（`cdn=china`）。协议插件按 `signCDN` 选择。
- 客户端 auth token 保存在插件数据目录的 `auth_token.txt`（私有，不得提交、不得贴进聊天），machine guid 在 `machine_guid.bin`。
- 授权状态可在管理端查看（绑定的 QQ 号与额度）；本机只读核对用 `GET /api/sign/info`（`Authorization: Bearer <token>`），返回 `user_id`、`groups`、`allowed_uins`、`permissions`。只记录字段是否存在、是否含目标 QQ 号与 `wtlogin.*`，不落盘原始响应。
- 授权模型是“一个 token 绑定若干 QQ 号（`max_uins`）”。绑定发生在带 uin 的初始化时；不带 uin 的首次扫码登录会在登录成功后再绑定。

### 4.1 错误语义分层

| 日志 | 含义 | 处理方向 |
| --- | --- | --- |
| `auth_token 校验通过` | 本地令牌与 `/api/sign/info` 预检通过 | 继续看下一步 |
| `online authorization or account binding required` | 服务端认为当前授权/账号绑定不可用 | 上游授权状态；必要时在管理端重新授权，不要改本地凭证 |
| `malformed response: invalid environment acknowledgement` | **客户端**校验服务端环境绑定应答失败 | 原生模块版本问题，查协议插件与目标架构构建 |
| `malformed response: invalid authorization response` | 同上，发生在授权信息解析 | 同上（上游 #942/#944） |
| `sign not initialized`、`sign failed for …`、`not initialized; call init() first` | 初始化失败后的次生错误 | 不要单独分析，回到第一条 `[Sign]` 错误 |
| `http 500 … auth lookup failed` | 签名服务侧故障 | 上游事件（#952）；按上游建议临时去掉 `--cdn china` |

设备环境绑定应答是**本地校验**：日志里出现 `invalid environment acknowledgement` 时，先怀疑客户端构建，而不是账号或网络。

## 5. 诊断手册

固定顺序，避免把不同层级的证据混在一起：

1. 容器层：`docker ps -a`、`docker inspect`（只看 mount/tmpfs/用户/只读，不要整份输出环境变量）。
2. 程序层：`docker logs --timestamps`，先找当次启动的第一条 `[Sign]` 日志。
3. 架构层：容器内 `uname -m`、`cat native/production/<target>/build.json`（确认实际加载的构建 ID）。
4. 授权层：只读 `GET /api/sign/info`。
5. 账号层：日志里的 `Online registered!`。
6. 协议层：OneBot `get_login_info`、`get_status`。
7. 业务层：Core 的 `unified-ops.py health`。
8. 用户层：手机实际收件。

### 5.1 原生模块 A/B 探针

用于在不登录 QQ 的前提下判断“带 uin 的初始化”是否通过。前提：**生产实例已停止**，否则两个进程会同时占用同一签名环境，结论不可信。

在候选容器内准备两份插件目录（`plugin-1.0.5`、`plugin-1.0.6`），用 CommonJS 直接 `require(<插件>/native/production/index.js)`，读取部署自身的 `auth_token.txt` 与 `machine_guid.bin`，调用：

```js
await native.init({ botVersion: '9.0.8', authToken, machineGuidHex, uin, cdn: 'cf' }, send, logger)
```

其中 `send` 只需抛错（探针不建 QQ 连接）。成功的判据是 `init` 在 1 秒内正常返回；失败会立刻抛 `malformed response: …`。注意原生模块会保持事件循环，探针进程需要外层 `timeout` 收尾。

## 6. 变更流程

任何涉及插件或实例配置的变更：

1. 记录 `docker inspect`、镜像 digest、`package.json` 版本、目标平台 `build.json` 构建 ID、关键文件 SHA-256。
2. `docker stop bff-qq-v2-llbot-trial`（停容器即可，不动 LaunchAgent、Core、微信）。
3. 备份 `<data>` 目录与插件目录到私有位置。
4. 下载官方 release 包，核对 GitHub 资产摘要（SHA-256）。
5. 覆盖插件时保留 `node_modules`（release 包只含 `lib`、`assets`、`native`、`package.json`）。
6. 启动后依次核对：`[Sign] init`、`Online registered!`、`OneBot V11 WebSocket server started`、Adapter `onebot_connected`、`unified-ops.py health`。
7. 保留回退包，观察一个完整登录周期后再清理。

禁止项（与项目既有约定一致）：`docker system prune`、删除 Docker Volume、清空 LLBot 数据目录、删除登录凭证、启动两个使用同一 QQ 号的实例、为修原生模块而放宽 tmpfs/只读/非 root 限制、绕过授权或改设备标识。

## 7. 回退

- 插件回退：停容器 → 用备份包解回插件目录 → 启动。回退后原故障现象会重现（带 uin 初始化失败），只用于区分新问题。
- 实例回退：把 `manager.json` 的 `autostart` 恢复为备份值即可，实例目录一直在。
- 容器回退：镜像 digest 未变，重建容器时按第 1 节的 tmpfs/TMPDIR/用户/只读/cap-drop 参数复刻。
- 数据回退：插件目录位于数据挂载内，容器重建或镜像升级不会把插件退回旧版；**但恢复旧数据备份会连同插件一起回到备份时的版本**，本次备份即 1.0.5。恢复数据后必须单独确认插件版本与原生构建 ID，否则会重新带回本故障。

## 8. 已知未决

- 12-04 的授权续期失败与上游授权服务状态的关系没有上游说明，只能确认升级插件后未再出现。
- 1.1.x 插件与 9.0.12 本体的组合未验证；升级应作为独立窗口，不与故障修复混做。
- 重复实例已停用但目录保留；是否彻底删除 `default` 实例目录待作者决定。

相关：[故障恢复记录](../validation/D14-llbot-sign-recovery.md) · [QQ 接入设计](D07-qq-integration.md) · [统一生产部署](D09-unified-production.md)
