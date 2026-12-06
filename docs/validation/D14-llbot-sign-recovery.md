# D14-M-FIX01 LLBot 签名初始化故障恢复

2026-12-05，北京时间。GitHub 与本地基线 `a5f0842`（`codex/d14-kimi-model`，Kimi 适配候选，本轮未上线）。生产运行 `3614b03`，LLBot 容器 `bff-qq-v2-llbot-trial`，镜像 `linyuchen/llbot@sha256:11b0eab4…`（LLBot 9.0.8，linux/arm64）。故障只发生在 QQ 网关一侧，微信三路、统一 Core 和 SillyTavern 全程未重启。

## 1. 故障时间与分层状态

| 层级 | 故障期间 | 恢复后（2026-12-05 20:39 起） |
| --- | --- | --- |
| Docker 容器 | 运行中，端口映射正常 | 运行中，同一容器、同一镜像 digest |
| LLBot 程序 | 运行，但签名模块初始化失败 | 运行，签名初始化通过 |
| QQ 账号 | 离线（会话恢复与二维码均失败） | 在线（原有存档会话直接恢复） |
| OneBot 11 | 3001 未监听 | 3001 监听，正向 WS 鉴权通过 |
| 统一 Core | `qq` 渠道离线 | `qq` 渠道 online，微信 `ilink` 同时 online |
| 用户手机 | 无回复 | 真实私聊已恢复：20:44–20:45 三轮消息全部完成回复投递（见第 11 节） |

- 2026-12-04 16:56，运行中的实例首次出现 `authorization renewal failed: online authorization or account binding required`，随后二维码请求持续失败。
- 2026-12-05 20:18，作者启动容器后进入签名初始化失败，错误固定为 `malformed response: invalid environment acknowledgement`，后续 `sign not initialized`、`sign failed for wtlogin.trans_emp`、`passwordLogin failed: not initialized` 均是其次生错误。
- 2026-12-05 20:39，替换协议插件后恢复：`[Sign] init` 通过，存档会话恢复成功（`Online registered!`），OneBot WS 服务启动，QQ Adapter 自动重连。
- 2026-12-05 20:44–20:45，恢复后首轮真实 QQ 私聊完成三轮问答，全部投递成功。

## 2. 已证实的根因

**协议插件 `@luckylillia-dev/plugin-nt-protocol` 1.0.5 的 linux-arm64 原生模块在校验签名服务的“环境绑定应答”（environment acknowledgement）时失败。**

LLBot 9.0.8 自带插件 1.0.5。该版本在传入已绑定 QQ 号（`init(uin=…)`）时会向签名服务提交设备环境并校验应答；1.0.5 的 arm64 构建把合法应答判为不合法，抛出 `invalid environment acknowledgement`。不传 uin 时不走该绑定步骤，因此同一容器内无 uin 的实例仍能生成二维码。

上游已在插件 1.0.6 修复（提交 `6d05f3d8`，标题 *fix: correct Linux native authorization response parsing*；发布说明“修复 Linux 原生授权响应解析”），四个 Linux 原生包全部重编。对照 `build.json`：`auth_confirm_info` 指令数由 1544 降至 261，arm64-glibc 构建 ID 由 `67bf3272…` 变为 `7fc03712…`，musl 由 `cc10255b…` 变为 `5ad0d2b2…`。

### 2.1 隔离 A/B 证据

在生产容器停止、候选容器（同镜像、同安全配置、数据副本、独立端口）内直接调用原生模块 `init()`，使用部署自身的 auth token 与 machine guid，不发起任何 QQ 登录：

| 输入 | 1.0.5（musl build `cc10255b`） | 1.0.6（musl build `5ad0d2b2`） |
| --- | --- | --- |
| `init(uin=<生产小号>)` | `INIT_FAIL … invalid environment acknowledgement`，0.86–0.95 s，3/3 复现 | `INIT_OK`，0.84–0.89 s，3/3 通过 |
| `init(无 uin)` | 生产实例可正常出二维码（未单独探针） | `INIT_OK` |

同一 token、同一 machine guid、同一主机、同一时刻，仅原生模块版本不同，结果相反。签名服务本身同期正常：`GET /api/sign/info` 返回 200，分组 `default`，`allowed_uins` 含生产小号，`permissions` 含 `wtlogin.*`，`max_uins=3`。

### 2.2 故障为何在 12-05 才暴露

绑定步骤在 1.0.5 上从未成功过：2026-12-01 21:49 的日志里已有同一条 `auto bind-uin … failed: malformed response: invalid environment acknowledgement; sign 继续`，当时是警告级、登录仍用二维码完成，因此被忽略。

12-04 签名续期失败后，12-05 重启时实例只能走“存档会话恢复”路径，这条路径在 `init` 阶段就带 uin，原警告变成致命错误；初始化失败又让整个签名模块停留在未初始化状态，于是随后的二维码回退也一起失败。这也解释了同日另一实例（无 uin）仍能不断生成二维码的现象。

### 2.3 尚未证实的部分

- 12-04 16:56 的 `online authorization or account binding required` 与上游授权服务状态有关，其触发条件未取得上游说明；插件升级后未再出现，但不足以证明 1.0.6 修复了该服务端行为。
- 事故前容器内确有重复实例：入口以 `--instance bff-qq-trial` 启动主实例，`manager.json` 又自动拉起 `default`。两实例共用同一 auth token、同一 machine guid 和同一 OneBot 端口配置。已按正常实例管理停用 `default`，但它是否参与 12-04 的授权续期失败，未取得证据。
- 12-04 首次失败前是否有过一次真实的登录态过期（导致必须走恢复路径），仅能从“Saved session expired”推断，未单独取证。

## 3. 排查过程

1. **只读环境审计**：确认实际生产目录为 `~/Library/Application Support/BigFatFishBot-D14/3614b03/`，LaunchAgent `v2.candidate.{core,qq,ilink}` 指向该目录；容器 `bff-qq-v2-llbot-trial`（`aafb6649a5d8`）运行中，旧容器 `bff-qq-v2-llbot-before-native-cache` 保持停止；TMPDIR、tmpfs、非 root、只读根文件系统、`cap-drop ALL`、`no-new-privileges` 均与既有修复一致；容器内 `aarch64`、UID 501/GID 20、`/run/llbot-native` 0700 且可执行。
2. **版本清点**：LLBot 9.0.8，`plugin-nt-protocol` 1.0.5，`plugin-onebot11` 1.0.4；原生模块按 musl 目标加载。
3. **日志时序还原**：区分 12-01 正常运行期、12-04 续期失败期、12-05 初始化失败期；确认 12-05 的 `sign not initialized` 是次生错误，主错误发生在它之前约 1.2 秒。
4. **实例核查**：容器内进程表确认 `bff-qq-trial`（PID 26）与 `default`（PID 27）两个 core 同时运行；`manager.json` 的 `default.autostart=true` 是来源。
5. **凭证与授权核查**：以只读方式请求 `/api/sign/info`，token 有效、分组正常、允许的 QQ 号正确，排除“未绑定/无分组”。
6. **原生模块直接探针**：在候选容器内对 1.0.5 与 1.0.6 做 `init` 对照，得到第 2.1 节结果。
7. **候选整机验证**：候选容器完整启动，未携带存档会话，二维码正常生成，确认插件替换不影响其余链路。
8. **生产替换**：停容器 → 备份 → 插件 1.0.5 → 1.0.6 → 停用 `default` 自动启动 → 启动容器。
9. **恢复验证**：签名初始化通过，存档会话恢复，OneBot WS 启动，Adapter 自动连接，Core 报告 QQ online。

## 4. 上游资料

- LLBot 官方仓库与发布：<https://github.com/LuckyLilliaDev/LuckyLilliaBot/releases>。9.0.8 之后的版本为 9.0.9–9.0.12；逐版本变更清单（含 `v9.0.8...v9.0.12` 的 24 个提交）均为插件市场、Satori、WebUI、更新器等改动，**不含签名链路修改**，因此升级 LLBot 本体不是本故障的修复项。
- 协议插件仓库与发布：<https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol/releases>。1.0.6（2026-11-29）发布说明：“修复 Linux 原生授权响应解析，并在扫码登录二维码下方增加手动刷新按钮”。
- 修复提交：`6d05f3d8` *fix: correct Linux native authorization response parsing*。
- 同类故障：主仓库 issue #942、#944（linux-arm64 原生模块把合法授权响应判为 `malformed response: invalid authorization response`，升级 1.0.6 后解决）。
- 同期上游服务事件：issue #952（`/api/sign/info` 500 `auth lookup failed`，维护者 2026-12-05 答复“先去掉 `--cdn china` 参数，后续会修复”）。
- 插件 1.1.5（2026-12-05）已发布，但 1.1.x 把原生二进制拆成平台包，依赖 LLBot 9.0.10+ 的依赖解析能力；本轮采用同一结构、同一 peer 依赖的 1.0.6，属于最小变更。

## 5. 实际修改

| 对象 | 修改 | 说明 |
| --- | --- | --- |
| `<LLBot 数据>/plugins/@luckylillia-dev/plugin-nt-protocol` | 1.0.5 → 1.0.6 | 只用官方 release 包覆盖 `lib`、`assets`、`native`、`package.json`，保留 `node_modules`；包 SHA-256 与 GitHub 资产摘要一致 |
| `<LLBot 数据>/manager.json` | `defaultInstance` 改为 `bff-qq-trial`，`instances.default.autostart` 改为 `false` | 消除重复实例；未删除任何实例目录 |
| Docker 镜像、容器、网络、挂载、tmpfs、seccomp、用户 | 未改动 | 镜像 digest 前后一致 |
| `plugin-onebot11` | 未改动（1.0.4） | 与 1.0.6 协议插件兼容 |
| 统一 Core、微信 Adapter、QQ Adapter、LaunchAgent、数据库、人格 | 未改动 | 未重启 Core 与微信 |

没有修改设备标识、machine guid、auth token、会话文件，也没有关闭任何容器安全限制。

## 6. 修复前后版本

| 项 | 修复前 | 修复后 |
| --- | --- | --- |
| LLBot | 9.0.8 | 9.0.8 |
| 镜像 | `sha256:11b0eab4…` | `sha256:11b0eab4…`（未变） |
| 协议插件 | 1.0.5 | 1.0.6 |
| arm64-musl 原生构建 | `cc10255b-c82f-4f60-adc9-7f63c6b27144` | `5ad0d2b2-999b-4c33-aa08-9b8bbcbe00d4` |
| 实例数 | 2（bff-qq-trial + default） | 1（bff-qq-trial） |
| Core 运行版本 | `3614b03` | `3614b03`（未变） |

## 7. 备份与回退

私有备份目录（未提交，权限 700）：`~/Library/Application Support/BigFatFishBot-QQ/llbot-backup-20261205/`

- `data-backup.tar.gz`：停容器后的完整数据挂载副本（含日志，不含体积过大的 WebUI 访问日志）。
- `plugin-nt-protocol-1.0.5.tar.gz`：替换前的完整插件目录。
- `container-inspect.json`、`image-inspect.json`、`image-history.txt`、`network-inspect.json`、`containers.txt`：容器、镜像与网络配置。
- `hashes-before.txt` / `post-fix-state.txt`：关键文件哈希与修复后状态。
- `native-arm64-glibc-build-before.json`：替换前原生构建信息。

备份可用性已实测：回退包解包后为 1.0.5、musl 构建 ID `cc10255b…`，与替换前一致；数据备份 tar 全量扫描通过；当前安装的 `linux-arm64-musl/LuckyLillia.NTQQ.node` 与官方 1.0.6 release 包内同名文件 SHA-256 完全相同（`055f2488…`），说明线上部署的就是官方产物，未经过本地修改。

回退步骤：

1. `docker stop bff-qq-v2-llbot-trial`。
2. 将 `plugin-nt-protocol-1.0.5.tar.gz` 解回 `<LLBot 数据>/plugins/@luckylillia-dev/`，保留原 `node_modules`。
3. 如需恢复实例行为，把 `manager.json` 的 `defaultInstance`/`autostart` 还原为备份中的值。
4. `docker start bff-qq-v2-llbot-trial`，确认日志回到 `[Sign] init`；回退后原故障会重现（带 uin 的初始化失败），仅用于排除新问题。

## 8. QQ 恢复结果

2026-12-05 20:39:37 启动容器（北京时间，日志 UTC 12:39:37）：

```
12:39:39.923  [Sign] auth_token 校验通过, 开始登录流程
12:39:39.927  Found saved session for UIN 307****979, attempting restore...
12:39:39.928  [Sign] init device.machine_id=2ea2738a... source=override
12:39:41.655  [QQ Server] Online registered!
12:39:41.693  OneBot V11 WebSocket server started 0.0.0.0:3001
12:39:42.073  [SignToken] acquired, ttl=86400s
12:39:42.384  onebot11-adapter ws connect /
```

- 未再出现 `invalid environment acknowledgement`（自 20:39 起 0 次；20:18:13–20:34:30 的旧运行期共 75 次）。
- 存档会话未过期，直接快速登录成功，无需重新扫码。
- QQ Adapter 在 `20:39:42` 自动记录 `onebot_connected`，未手工重启。

## 9. OneBot 在线证据

以部署自身的 WS 地址与 token 从容器内查询（地址 `ws://127.0.0.1:33001/`，宿主侧映射不变）：

```json
{"login_info":{"retcode":0,"data":{"user_id":307****979,"nickname":"taffy"}},
 "status":{"retcode":0,"data":{"online":true,"good":true}}}
```

`unified-ops.py health` 同期输出：`core 200`、`qq online`、`ilink online`、`llbot running`。

只读复查好友接口：`get_friend_list` retcode 0、好友数 4，`get_group_list` retcode 0、群数 0，说明恢复的是可用的 QQ 会话而不只是心跳。`get_status.stat.message_received` 当时仍为 0，即恢复后尚无新入站消息。

连接层另有独立证据：容器内 `netstat` 显示宿主（`172.19.0.1`）到 `3001` 存在一条 `ESTABLISHED` 连接，LLBot 日志同期持续记录 `meta_event` 心跳，说明 Adapter 的正向 WS 是活动会话而非一次性握手。

> 注意 `docker logs --since` 不带时区后缀时按宿主本地时区解释；引用 UTC 日志需写 `…Z`，否则会把旧运行期的错误算进来。

## 10. 微信与数据影响

- 微信 Adapter 未重启：Core（PID 24004）、QQ Adapter（24017）、微信 Adapter（24019）启动时间仍为 2026-12-03 10:26。
- 微信三路绑定 `owner`、`friend1`、`friend2` 均在最近日志中活动，故障期间仍有正常回复投递（20:24 一次 `ilink_send_response` HTTP 200）。
- 两库只读完整性与外键检查：QQ `integrity_check=ok`、外键违规 0；微信 `integrity_check=ok`、外键违规 0。
- 模型仍为 `deepseek-flash`，人格与引擎映射未变（`ace_taffy`/`shen_jianwei` → SillyTavern，`default` → Legacy），人格版本未改。
- 日志中未见 UNKNOWN 消息重发，未见新增外键错误。

## 11. 恢复后的真实 QQ 收发

恢复后约 5 分钟，生产小号收到连续真实私聊，全部由 TAFFY v2（SillyTavern）生成并完成分片投递：

| 时间（UTC） | 分片 | 已受理 | 拒绝 | UNKNOWN | 状态 | 回复字数 |
| --- | --- | --- | --- | --- | --- | --- |
| 12:44:37 | 2 | 2 | 0 | 0 | completed | 22 |
| 12:44:52 | 3 | 3 | 0 | 0 | completed | 55 |
| 12:45:07 | 1 | 1 | 0 | 0 | completed | 69 |
| 12:45:19 | 1 | 1 | 0 | 0 | completed | 30 |
| 12:45:27 | 3 | 3 | 0 | 0 | completed | 41 |
| 12:45:38 | 3 | 3 | 0 | 0 | completed | 41 |

约 1 分钟内 6 轮问答、13 片全部受理，没有拒绝分片、没有 UNKNOWN 回执、没有重复投递。OneBot `get_status.stat` 的 `message_sent=13` 与分片总数一致，`message_received` 同步增长到 7，Adapter 与 Core 两侧记录一一对应，说明这是一段持续会话而不是单次握手。

入站接收、Core 调度、TAFFY 生成与分片发送在同一条链路上闭合，四层证据（容器 / 程序 / 账号 / 平台受理）至此齐备。命令级复核（`/status`、`/model`）与手机屏幕上的实际显示仍建议作者过一遍；终端侧能证明到“平台逐片受理”这一层。

## 12. 后续工作

- 观察一次完整的登录态过期周期，确认真实过期后能正常回到二维码登录（1.0.6 已修复带 uin 的初始化，预期可自动回退到扫码）。
- 评估 LLBot 9.0.12 + 协议插件 1.1.x 的升级窗口；两者与本故障无直接关系，不应与故障修复混在一起。
- 若上游再次出现 `auth lookup failed`（#952），按上游建议先移除 `--cdn china`，不要改本地凭证。
- 微信侧的授权与人格验收不受本轮影响，Kimi 上线仍按原计划暂停。

相关：[维护设计](../design/D14-llbot-maintenance.md) · [QQ 接入设计](../design/D07-qq-integration.md) · [D09 试点部署](D09-qq-pilot-deployment.md)
