# D07 · 普通 QQ 渠道与后台运行

OneBot 11 正向 WebSocket 使用独立 Bearer Token，仅连接环回。QQ 好友文本事件经过 V2 信封交给统一 Core。审批、同意、角色、工具和记忆沿用已存在的 Bot。Core、渠道、LLBot 分进程。LLBot 登录凭证留在隔离容器的专用目录；Core 只持有渠道 API 令牌，不持有 QQ 登录凭证。

生产候选使用分离的 `core.env`、`qq.env`、`ilink.env`，角色和作者剧情库使用分离目录。独立 Core SQLite 按渠道、机器人账号、发送方和人格隔离。Core 数据目录已存在且非专用目录时拒绝启动，并用进程锁防止同库多 Core。相同系统用户的 V2 QQ Adapter 按 QQ 账号号互斥，独立测试探针需按运维步骤退出。

## 运行管理

1. 在独立 0700 目录保存 `services.json`，参考 [配置示例](../../deploy/v2-services.example.json)。配置文件和各服务的 `.env` 使用 0600。
2. `core.env` 设置模型 Key、角色目录、私有剧情库、限额及所启用渠道的 `BFF_V2_QQ_TOKEN` / `BFF_V2_ILINK_TOKEN`。`qq.env` 只保存 `BFF_V2_QQ_TOKEN` 和 `BFF_V2_ONEBOT_TOKEN`，`ilink.env` 只保存 `BFF_V2_ILINK_TOKEN`。为管理台单独设置 `BFF_V2_ADMIN_KEY`，每个用途使用不同随机值。
3. `uv run --locked python scripts/unified-ops.py --config /path/to/services.json render core` 和 `render qq` 生成独立候选 LaunchAgent。使用相同命令结构，先 `start core`、`health core`，再 `start qq`。操作还支持 `status`、`logs`、`restart`、`stop`。LLBot 用同一入口的 `status llbot` 等 Docker 子命令管理，独立于 V2 进程；不要用原始 Docker 日志作为公开证据。
4. LLBot 继续使用隔离 ARM64 容器和 `TMPDIR=/run/llbot-native` 的专用 0700 缓存。普通 `/tmp` 保持 noexec。管理页 33080 与 OneBot 33001 只绑定环回。 OneBot 受理回执与手机真实收件独立验收。
5. 停止时先终结收件操作并等待当前回复完成，再 `stop qq` 和 `stop core`。iLink 可按同样方式独立管理。只有授权窗口才切换既有生产账号。

## 集中手机清单

- 两位正常 QQ 好友先各发 `/status`。管理员用编号审批、授权 VERA 和 TAFFY；普通用户试 `/persona-admin list`。读隐私说明后由各自发 `/consent`。验证普通用户无法代自己审批。
- 双方用 Default 先各记不同无隐私合成代号，再同时追问自己的代号。随后分别切换 VERA、TAFFY 用普通日常句聊天，`/persona` 确认版本，`/memories` 检查旧角色代号未带入，分别产生新角色记忆；切回 Default 检查旧记忆保留。
- 普通问答确认后，用 `/calc (47*19)-56`、`/time`、`/timezone Asia/Shanghai`、`/tools` 验证本地工具。获本轮费用批准后，Default 用 `/search Python 3.12.0 release date site:python.org`、`/sources` 与续问验证引用，VERA 用虚构话题验证区分。
- 分别重启 Core、QQ Adapter、LLBot，每次先确认可用，再各发一条 `/status` 或 `/memories`。在隔离库验证撤销授权、`/reset` 和 `/forget`。
- 按「两部手机各自收到」「回复未串线」「失败及恢复」汇报。无需提交聊天原文、申请编号或登录凭证。
