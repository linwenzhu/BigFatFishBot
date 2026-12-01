# D05 · 统一 AI 后端 V2 验收

基于 `f9d294d`，在 macOS ARM64、Python 3.12.14 和专用临时 SQLite 环境完成。生产微信继续由原服务运行。

## 自动化及本机启动

| 验收项 | 结果 |
| --- | --- |
| FastAPI 启动、健康检查、入站、领取、回执、重复提交及关闭 | 实际用 `bigfatfish-v2 core --demo` 在本机 TCP 环回验证，使用临时数据库和合成事件。 |
| OneBot 11 双好友流程 | 真实环回 WebSocket 上使用模拟网关，覆盖机器身份核验、好友私聊、审批、隐私同意、普通用户权限、私有人格授权、并发回复及接收人路由。模拟网关断线后重新鉴权，重复事件未触发第二次模型调用。 |
| 多人格与多渠道隔离 | 使用 TAFFY、VERA 及默认助手，验证记忆隔离、角色切换恢复、重启恢复。向 iLink SDK 和 QQ 注入相同账号、发送人和事件编号，两个渠道仍使用各自的审批和历史。 |
| iLink | SDK 模拟 HTTP 传输完成轮询、收发、回复上下文令牌传递和游标写入。 |
| 回复及回执 | 单段领取一次、回执幂等、失败只保留已受理前段。异渠道不能读写任务，重复 ID 的负载冲突返回 409。 |
| 回归 | `pytest -q tests research/taffy/tests` 通过 235 项。 |

模型调用使用离线替身；V2 的真实 DeepSeek、QQ 和 iLink 在线联调尚未执行。常规测试命令：

```sh
uv sync --locked
uv run --locked ruff check src tests
uv run --locked pytest -q tests research/taffy/tests
```

## 真实普通 QQ 路线

LLBot 9.0.8 官方发行方的 Docker 镜像在本机 Docker Linux ARM64 上实际启动。镜像固定为 `linyuchen/llbot@sha256:11b0eab4fd2775fc114a89a03972020b45cdaebddb13c21d67785d5a59ae3b54`。容器使用非 root、只读根文件系统、独立可写试验目录、独立 Docker 网络，移除 Linux capabilities，两处宿主端口仅绑定 `127.0.0.1`。管理页 `33080` 实际返回 HTTP 200。NTQQ 1.0.5 和 OneBot 11 1.0.4 实际加载。OneBot 已配置独立鉴权，当前等待 QQ 登录，`33001` 尚未完成真实 WebSocket 握手。 [LLBot 配置文档](https://luckylillia.com/guide/config) · [NTQQ 插件源码](https://github.com/LuckyLilliaDev/lucky-lillia-plugin-ntqq-protocol)

启动日志明确提示缺少 `Auth Token`。已安装插件的 WebUI 确认 Auth Token 校验通过后才可显示二维码。作者可在 `bff-qq-trial` 实例的「NTQQ 协议」页点击获取并填回，随后用独立小号扫码。该令牌由 LuckyLillia 第三方签发。原生组件对签名操作接收 QQ 号、设备标识及待签协议包，验证码处理可能涉及 LuckyLillia 服务。授权未完成前，登录与手机双向收发均待验证。 [第三方授权页](https://auth.luckylillia.com)

下一轮真实验收复用 D04 探针，目标为普通号登录、两位好友各自添加和确认实际收到回复。验收记录仅保留脱敏状态和测试结果。当前真实手机收发为 0/2，V2 仍只接合成的 QQ 流量。 [真人验收步骤](D04-qq-real-message.md)

## 真实 QQ 与隔离 V2 实例

2026-12-01 21:56（北京时间），双好友手机探针 2/2 通过后，使用同一个在线网关启动独立 FastAPI Core 和 OneBot Adapter。两位已同意的好友从手机 QQ 分别发 `/status`。Core 实测收到两位的请求，新 SQLite 写入两个独立用户作用域和两条去重记录，作者确认收到状态回复。报告不保存或公布申请编号。

只读检查 SQLite 完整性正常、外键违规 0、同意存储用户数 0、模型请求 0。退出码为 0。试验实例已停止，LLBot 网关与生产 iLink 仍在运行。真实 DeepSeek 聊天、真实人格与长期记忆及网关重启恢复仍待验收。 [双好友手机探针证据](D04-qq-real-message.md#双好友真实手机收发)
