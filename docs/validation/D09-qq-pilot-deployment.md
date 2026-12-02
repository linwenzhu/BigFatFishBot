# QQ 独立试运行部署记录

2026-12-01 至 2026-12-02（北京时间）。运行程序固定为 `0d815d14a3a1e4540ac3b019f0da8ad1870f263e`，从 Git 归档构建锁定的 Python 环境和 Web 产物。部署使用现有 V2 对话引擎。QQ Core、QQ Adapter 和 LLBot 独立于微信生产服务。

## 数据、后台与费用

- 使用已经完成审批、隐私同意及人格授权的 QQ 专用 v9 试验库。通过 SQLite Backup API 生成一致性备份并保存 SHA-256，再独立升级至 v10。v10 保留两位用户、两份同意和四条私有人格授权。完整性检查正常，外键违规为 0。
- QQ 登录和 OneBot 鉴权已验证。LLBot 继续运行在 ARM64 容器中，根文件系统只读，原有容器权限保留，`/tmp` 保持 noexec，`TMPDIR=/run/llbot-native`。33080 和 33001 仅发布到环回地址。
- 从 Documents 初次启动的 LaunchAgent 未能提供健康端点，最终在用户私有 Application Support 目录部署同一固定版本。Core 和 QQ Adapter 分别由独立 LaunchAgent 托管，使用 `RunAtLoad` 和非正常退出自动恢复。
- 两个服务各自接受一次无在途任务的独立异常退出演练，均观察到新 PID，另一个进程不变。Core 健康检查恢复。期间 QQ 登录会话失效，Auth Token 保持有效。作者正常续登后，Adapter 无须修改配置即重新建立 OneBot 会话。
- 上线核查观察到一个 QQ Adapter 进程和一个 OneBot Python WebSocket 客户端。管理员、角色及工具状态使用原 V2 权限机制。已验证 Default v1、VERA v6、TAFFY v1 和 VERA 有限视角库。
- 作者已批准按北京时间每日最多 24 次模型请求和 0.10 美元模型预算。使用现有 `deepseek-flash`，按高峰输入缓存未命中和输出费率保守估算。计算及时间等本地工具启用，联网和付费 REST 关闭。金额来自本机预算账本。 [DeepSeek 官方费率](https://api-docs.deepseek.com/quick_start/pricing/)

## 管理入口及命令

Web 管理台仅监听 `http://127.0.0.1:8810/admin/`，初始管理凭证保存于专用目录的 `state/web-admin-key.txt`，权限 0600。登录凭证独立于 QQ Auth Token 和 Core 渠道 Token。实际部署验证了无登录与仅有渠道凭证时均返回 401，独立管理会话可查看 v10、在线 QQ 和人格版本。

在 Mac 本机执行：

```sh
pilot="$HOME/Library/Application Support/BigFatFishBot-QQ/0d815d1"
ops() {
  "$pilot/app/.venv/bin/python" "$pilot/app/scripts/unified-ops.py" --config "$pilot/state/services.json" "$@"
}

ops health core
ops health qq
ops status llbot
ops logs core
ops logs qq

# 按需启动，先 Core，再 QQ
ops start core
ops start qq

# 只重启指定服务，先等待正在发送的任务结束
ops restart core
ops restart qq

# 停止 QQ 后台，不影响 LLBot 或微信
ops stop qq
ops stop core
```

两个 LaunchAgent 的编号为 `com.bigfatfishbot.v2.candidate.core` 和 `com.bigfatfishbot.v2.candidate.qq`。停止当天会话后，已安装的 RunAtLoad 项在下一次登录时可重新加载。如需跨登录暂停，应仅对上述两个 QQ 项执行 `launchctl disable`，恢复前重新 `enable`。

## 回滚

先停独立 QQ Adapter，再停 Core，保留当前 v10 库的 SQLite 一致性备份和最新回执。原 v9 一致性备份位于 `backups/v9-core/bot.sqlite3`。需回到旧 SQLite v9 时，使用候选的 `scripts/migrate-v2.py --restore-v9` 把该备份复制到全新回滚目录，搭配 v9 兼容的旧程序。避免原地降级数据库或重放 UNKNOWN 消息。此流程不需要停 LLBot 或微信。 [副本迁移设计](../design/D09-unified-production.md)

## 手机验收

集中清单覆盖 Default 问答、`/remember` 和模型召回、VERA 日常互动、TAFFY 日常互动及计算。报告区分已知模型请求和平台受理与用户实际手机收件。

| 检查 | 当轮证据 |
| --- | --- |
| TAFFY v1 真实模型 | QQ 通道已留下 3 轮成功历史，DeepSeek 共输入 3,049、输出 179 Token。模型延迟 1.611–1.707 秒，中位数 1.667 秒。 |
| 平台发送 | 本次试运行的 SQLite 有 8 段回执处于 ACCEPTED。上一轮双好友手机探针通过 2/2。本轮手机收件明细等待作者回报。 |
| Default、VERA、明确长期记忆及工具 | 人格配置加载通过。集中清单已发出，截止报告时未看到对应的模型轮次、测试记忆或计算调用。 |
| 费用 | 已发生 3 次模型调用，预算账本估算 0.001131 美元，新增联网调用为 0。 |

后续使用独立试运行实例继续体验。QQ 登录会话仍可能过期，届时通过本地 LLBot WebUI 续登。若手机反馈收件异常，优先查看 Core 与 QQ Adapter 的脱敏日志，核对平台回执，保留 UNKNOWN 状态。
