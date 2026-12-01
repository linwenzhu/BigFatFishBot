# D04 · OneBot 11 正向 WebSocket 接入设计

本阶段先验证同一个普通 QQ 账号能与两位已同意的好友独立私聊。首选网关是 LLBot。独立探针复用现有 `aiohttp` 和私有配置读取工具，不启动 Bot、模型、生产 SQLite 或微信。生产适配器等真实试验通过后实施。 [R04 调研](../research/R04-qq-personal-account.md)

## 第一阶段已实现

- 仅连接明确的本机 `ws://127.0.0.1:<端口>` 或 `ws://[::1]:<端口>`，用 `Authorization: Bearer` 鉴权，禁止重定向。协议服务、WebUI 监听范围需从运行环境另外检查，探针地址无法证明网关的监听范围。已核对 LLBot v9.0.8 归档默认模板支持 `host`，正向 WS 默认关闭。试验应保留回环、显式启用正向 WS、设置非空 Token、使用数组消息、关闭自身与离线回放及其他协议。
- 握手依次请求 `get_login_info`、`get_status`、`get_friend_list`，核对预填机器人号、在线状态与两位已同意好友。重连重新校验身份。请求只在单一读取循环内相关 `echo`，限时并暂存有界事件；业务错误与结果不明分开。
- 只响应预填好友发送的本轮随机挑战 `/ping <挑战码>`，每好友至多一次尝试。要求 `post_type=message`、`message_type=private`、`sub_type=friend`、正确 `self_id`、接收端非机器人、且全是文本段。普通消息、临时会话、群和自身事件不参与。相同事件或重连重放不会导致再次发同轮回复。
- 固定回包 `pong <挑战码>` 发给该入站事件的好友。`retcode=0` 和返回的消息标识是接口证据，手机实际显示由参与者确认。超时或连接断开后保留结果不明，同轮不自动重试。非提示回复只允许显式选定一位已同意的好友并加确认开关，每次最多一条。
- 报告保存时间、好友标签、事件类型、HMAC 化的机器人和消息标识、API 结果，用户界面只显示合成探针的挑战码。Token、真实 QQ 号、好友列表和聊天正文不写报告。

[OneBot 11 WebSocket 规范](https://github.com/botuniverse/onebot-11/blob/master/communication/ws.md) · [私聊事件规范](https://github.com/botuniverse/onebot-11/blob/master/event/message.md) · [接口规范](https://github.com/botuniverse/onebot-11/blob/master/api/public.md) · [LLBot 配置](https://luckylillia.com/guide/config)

## 真实验收通过后的实现范围

新增 `src/bigfatfish/channels/onebot.py`。适配器通过 `Message(channel="qq", account=登录 QQ 号, sender=好友 QQ 号, message_id=标准化事件 ID)` 调用现有 Dispatcher，使用现有 `Message.user` 和 SQLite 去重边界。账号号和好友号来自数值 ID，昵称仅展示。确认 OneBot 真实实现的消息标识类型、复用范围和序列化规则后，再确定适配器是否容纳非整数实现。事件分流不能堵塞同一 WebSocket 上的 API 回执，正式实现需要有界分发队列与请求等待上限，外发结果不明时避免重放。现有 `Store.claim()` 是处理前去重，不能据此承诺发送失败或进程崩溃后能补发。首版准备明确记录结果不明和人工复核边界，再按真实行为决定是否需要持久化出站任务。

QQ 使用独立审批、隐私同意、管理员申请编号和私有人格授予。默认人格仍是 default，VERA 和 TAFFY 通过现有账号授权获得。长期记忆按 `user_id` 与人格隔离。同名微信与 QQ 不建立关联，已有微信配置和运行方式继续沿用。目前 `/ping` 属于渠道探针，正式 QQ 适配的健康命令应明确覆盖审批、同意和权限规则。网络异常后的身份复核、SQLite 独立试聊、与 DeepSeek 的实际对话和后台恢复属于下一阶段。群聊、图像、语音及定时主动发送留作单独需求。

正式适配前必须取得两位好友的真实手机证据及一次恢复验证。若 QQ 厂商策略或组件来源无法满足任务条件，候选保留在调查状态。切换官方机器人身份视为产品需求变更。
