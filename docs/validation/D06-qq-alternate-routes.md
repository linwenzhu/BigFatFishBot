# D06 · 普通 QQ 号独立路线验证

日期为 2026-12-01。V2 基线为 `0e4801d`。LLBot 的第三方 Auth Token 已由作者申请，目前等待签发。此轮继续使用 V2 Core API 和 OneBot Adapter，跨平台身份关联、聊天历史共享及记忆合并暂缓。

## OpenQQ

上游公开 `main` 在 `9b94a3a` 清空源码和构建说明。GitHub API 的发行列表为空，latest 接口返回 404，远端无标签。目前 README 指向 QQ 群获取产物，公开发布渠道缺少可核验发行件。曾被索引的 ARM64、扫码与 OneBot 11 说明属于历史资料。 [固定提交](https://github.com/feijx3/OpenQQ/commit/9b94a3ab8f7d62d313fa8d66bd4110c8eae61d1e) · [发行页](https://github.com/feijx3/OpenQQ/releases)

**本机实测**。在 ARM64 Docker 29.9.2 上用 `docker buildx build --platform linux/arm64 --network none --file Dockerfile .` 从上游工作树构建，退出码为 1，错误为 `the Dockerfile cannot be empty`。停止这条路线。登录、认证依赖及好友私聊兼容性无法继续验证，手机确认 0/2。

## Waylay

GitHub 最新版本为 2026-11-30 发布的 `v0.4.5`，提交 `707de33`。发布仅含 GitHub 自动生成的源码压缩包。Docker Hub 实际查询发现 `micuks/waylay:0.4.5` 缺失，`latest` 是单一的 Linux amd64 manifest。本机为 Linux ARM64 Docker，候选路径是用固定源码结合腾讯的 Linux ARM64 QQ 3.2.36-55123 包构建。上游 Windows 路径采用 WSL2／Docker；其运行边界仍是 Linux。 [固定版本](https://github.com/Micuks/waylay-qq-bridge/releases/tag/v0.4.5) · [Dockerfile](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/Dockerfile) · [部署说明](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/README.md)

源码 Docker Compose 使用 UID 1000 并允许非特权容器。随包启动脚本为容器内 Electron 使用 `--no-sandbox`，这削弱了应用内的第二层隔离。固定版本的正常登录流程是 QQ 手机扫码。源码未发现 LLBot 风格的第三方注册 Token。上游报告已使用普通 QQ 扫码及群聊，并验证 OneBot 和 Milky 只读接口，缺少两位好友手机收件结果。 [启动配置](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/docker-compose.yml) · [启动脚本](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/startup.sh) · [上游验证](https://github.com/Micuks/waylay-qq-bridge/releases/tag/v0.4.5)

- 正向 WebSocket 接受 Bearer Token。源码具备 `get_login_info`、`get_status`、`get_friend_list`、`send_private_msg` 与 `sub_type=friend` 的文本事件，符合 V2 当前接口形状。网关用内存计数生成整型入站消息编号，重启后会从头分配，可能被 V2 持久去重错判。真实接入前需保留能跨重启稳定映射的原生事件标识。 [WS 鉴权](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/src/onebot/adapter.js) · [私聊动作](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/src/onebot/actions.js) · [事件编号](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/src/onebot/events.js)
- 管理端提供无鉴权的原生 RPC，必须留在容器内。上游默认日志可能含配置令牌、QQ 身份和原生事件预览。真实试验需要关闭这些日志，并在本机环回只提供带 Bearer 的 OneBot 入口。 [管理端](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/src/server.js) · [配置日志](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/src/index.js) · [事件日志](https://github.com/Micuks/waylay-qq-bridge/blob/v0.4.5/src/bridge.js)

腾讯固定 ARM64 安装包下载及格式检查通过，SHA-256 为 `9cb27974987d012d4997f7f86c5dabae0e8393f309c3171913a4eb815f771b25`。上游 Node 单元测试 19/19 通过。以其原始事件翻译器的两个新实例生成合成私聊事件，模拟进程重启，两次均得到 `message_id=1`，复现了编号复用。

## GUI Automation

**Mac 当前优先验证官方 QQ**。本机 macOS 26.6.2 ARM64 已安装 QQ 7.0.0（52194），包含原生 ARM64 二进制。原生 `codesign --verify --strict` 校验通过，签名方为腾讯 Developer ID 团队 FN2V63AD2J。检测到已有一个 QQ 进程，避免读取现有桌面会话。后续用独立 macOS 标准用户或隔离桌面会话正常登录普通测试小号。 [Apple 标准用户设置](https://support.apple.com/guide/mac-help/mh15191/mac)

**本机实测**。Swift 只读探针通过编译，`--preflight` 返回 `{"trusted":false}`。在权限不足时，结构探针会在接触 QQ 进程前退出。获得隔离会话的系统辅助功能授权后，探针可统计 AX 角色、可写编辑器和可按压按钮的数量，只输出结构统计。当前尚未确认登录后能读取消息正文、取得稳定好友身份或正确发送。 [探针](../../scripts/qq_ax_structure.swift) · [Apple Accessibility API](https://developer.apple.com/documentation/applicationservices/axuielement_h)

在隔离桌面会话中可从仓库副本编译并运行：

```sh
mkdir -p "$HOME/qq-ax-test"
xcrun swiftc -module-cache-path "$HOME/qq-ax-test/cache" \
  -o "$HOME/qq-ax-test/qq-ax-structure" scripts/qq_ax_structure.swift
"$HOME/qq-ax-test/qq-ax-structure" --preflight
```

通过 macOS「系统设置 → 隐私与安全性 → 辅助功能」给予该测试进程权限。接下来仅针对已经登录的隔离 QQ 测试会话，用该会话的 QQ 进程 PID 运行 `qq-ax-structure --probe-test-account PID --confirm-isolated-test-account`。控件结构探测阶段只回传 JSON 统计。视窗里的正文、标题与账号值无需发回。

| Windows 项目 | 当前证据 | 接入边界 |
| --- | --- | --- |
| QQSafeChat | `bdf14db`，Release-1.3.0+20260727，未附加打包二进制。Windows UIA 可绑定一个消息列表、输入控件和发送按钮。 | 单窗口设计、自带 AI 和历史。可参考控件识别，欠缺稳定的双好友路由和 OneBot 接口。 |
| AstrQQBridge | `6fb6c2b`，无 Releases。以前台窗口、进程、控件和草稿检查约束发送，使用自有 WS。 | 交互式 Windows 会话中每位好友单开窗口。上游后台写入失败、真实端到端待测。 |
| qq-onebotv11-uia-bridge | `f90d0fc`，无 Releases。以反向 WS 发送 `friend` 私聊事件并提供 `send_private_msg`。 | V2 当前用正向 WS。该项目用昵称找到第一个同名 UI 行，登录信息来源于配置，消息编号重启复用；发送依赖前台和剪贴板。真实试验需独立桌面、可验证的好友身份、持久消息标识和脱敏输出。 |

本机未发现已安装的 Windows 虚拟机宿主。Windows UIA 为需要交互式 Windows 的备选，三份项目均未在本机执行。 [QQSafeChat 固定源码](https://github.com/TheD0ubleC/QQSafeChat/tree/bdf14db8a6c03525f83412515b55f988b1ec9cae) · [AstrQQBridge 固定源码](https://github.com/zhouwu97/AstrQQBridge/tree/6fb6c2bd8ad1b40eb5fb1de5fc669e56826b7102) · [OneBot UIA 固定源码](https://github.com/seasonQAQ111/qq-onebotv11-uia-bridge/tree/f90d0fc8063396e4cb7513fb1567df79a40e01d5)

## 真人验收条件

1. 作者在隔离环境按官方入口登录测试小号，由两位好友通过普通加好友流程被接受。
2. GUI 先核对两个会话分别暴露消息、编辑控件和可验证的好友身份。只有昵称、无法校验当前前台会话或存在草稿时停止发送。GUI 可直接接现有 V2 Core API。
3. OneBot 用现有探针核对登录身份、好友列表和两组独立挑战。回复须由两位好友各自在手机确认；接口确认仅表示接收了发送请求。通过后用独立 V2 测试库复核人格和记忆隔离。 [既有探针](D04-qq-real-message.md)
4. 当前所有路线的真人手机收发为 0/2。现有微信 LaunchAgent 保持运行。

现有 QQ 探针和统一后端的 14 项定向回归通过，Ruff 通过。
