# 项目进度

- S0：工作区确认，macOS arm64、Python 3.12.14、uv 0.12.7 可用。完成两个微信仓库源码静态调研。真人扫码、收发和两账号隔离待现场验证。
- S0 环境验证：锁定 42 项依赖并完成安装，成功导入 OpeniLink、aiohttp、aiosqlite。
- S1：DeepSeek 异步客户端通过 5 项 HTTP 模拟测试。真实模型请求待配置 API Key。
- S2：统一消息、按用户调度、SQLite 对话核心完成，Ruff 检查和 3 项调度测试通过。
- S3：iLink 扫码、手机 PIN、发送、游标和微信客服回调完成，6 项渠道模拟测试通过。真人微信验收待授权。
- S4：审批、封禁、管理员鉴权、持久去重、用户限流、用户内顺序和全局模型并发均通过行为测试。
- S5：记忆压缩、偏好、/reset、/forget 与授权重置通过自动化测试；在线 SQLite 备份可独立打开并通过完整性校验。
- S6：修复 iLink HTTP 状态异常的退避路径，验证退出信号、终端全链路、UTF-8 分段和默认隐私说明。
- S7：完成 macOS、数据库、微信验证与 Linux 部署脚本以及 systemd、反代示例。目标目录已安装锁定依赖，24 项测试和 Ruff 全部通过，实跑本地启动与备份。
- 真实 iLink 二维码接口返回 HTTP 200 和所需字段。真人扫码及微信收发、真实 DeepSeek 调用、Linux 上线待现场验收。操作步骤见 README.md 与 TEST_REPORT.md。
- 交付复核：新增 iLink 双账号凭证与游标重启恢复测试，25 项通过；锁定发布安装和 CLI 入口可用。

## 普通微信和 QQ 专项调研（2026-11-29）

- 项目验收改为两条独立普通账号上由两位好友直接加号、私聊及收发。完成本机微信/QQ/App 架构、权限及 ARM64 Linux 容器预检。
- 微信拟验证 macOS AX 路由，Windows wxauto4 为备用；当前无稳定身份及台前/恢复实测。NapCat 官方公开项目已结束，保留 OneBot 11 接口设计，LuckyLillia v9 作为待核验候选。
- 平台许可和用户授权仍待确认，QQ 还需核验真实运行组件来源。未启动实号试验。详细候选与验收矩阵见 docs/channel-feasibility.md。

## iLink 正式验收与 QQ 供应链探索（2026-11-29）

- 正式验收优先 iLink，普通个人微信调研暂停。现有 DeepSeek Key 已通过真实 API 测试，.env 权限修为 0600。用户扫码并确认真实 pong，真实管理员和两轮回忆已通过。
- iLink 后台服务在 Mac 实际退出并重启，沿用凭证。仅对该进程制造一次 TCP 连接失败，验证自动退避和真实轮询恢复。正式服务使用 macOS 用户登录启动配置。第二个微信账号、微信端默认阈值记忆压缩、企业微信客服及整机重启待验。
- 隔离临时 SQLite 用真实 DeepSeek 验证人格、压缩回忆和双测试用户隔离。
- LuckyLillia 两个固定版本 npm 包已核对 SHA-512、声明的发布来源及原生架构。0 条 npm 已知公告不覆盖原生组件。补充 Lagrange、acidify、SnowCatQQ，保留 OneBot 11，暂无获准且达到安全门槛的 QQ 实号网关。
- 详见 docs/wechat-live-acceptance.md、docs/qq-gateway-security-review.md 和 TEST_REPORT.md。
