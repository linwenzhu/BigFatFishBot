# D11 QQ 与微信正式切换

2026-12-02，北京时间。作者批准直接上线，并暂停独立付费补测和人工质量评审。正式程序固定为 `f7b6e9e964290c239cf1a58166ab302e2f78c986`。原生 SillyTavern 固定为 `82b64a45c34facbc98ff4b9f33c067d3ccab6a17`。VERA v6 和 TAFFY v1 在两个渠道均配置 SillyTavern。Default v1 保持 Legacy。当前未合并两个渠道的账号、数据库和记忆。

## 运行与数据验证

| 服务 | 启动及实际状态 |
| --- | --- |
| SillyTavern | 独立 macOS LaunchAgent 托管，只监听回环 `127.0.0.1:18755`。实际返回的 Prompt Manager 源码与锁定上游文件一致。 |
| QQ | 新 Core 在原地址 `127.0.0.1:8810` 返回健康状态。原适配器恢复，用既有鉴权连到原 LLBot。渠道健康接口返回 online。管理页 HTTP 200，匿名管理 API HTTP 401。 |
| 微信 | 新进程加载原角色公开配置及私有剧情目录，三个既有绑定的首次轮询连接均有日志。未新建绑定。 |

- QQ 首次向旧 Core 发送终止信号后，旧 LaunchAgent 自动重新启动了它。此时还未迁移数据库。改为先确认队列全空，再卸载旧 LaunchAgent 并等待退出，重新执行后完成切换。
- QQ 从停服后的 SQLite v10 一致性备份迁到独立 v11 副本。39 张原表逐表比对，行数和原字段内容一致，完整性及外键检查正常。
- 微信从停服后的 SQLite v9 一致性备份迁到独立 v11 副本。35 张原表逐表比对，原字段内容一致，完整性及外键检查正常。三个原始绑定文件及其最新游标按字节核对拷贝。
- 两端启动日志确认 SQLite v11、角色版本和生效引擎。QQ 保留原先每日 24 次和 0.10 美元配置。微信配置 Flash 输入、输出的峰值单价用于新引擎的单轮预算，原每日额度与联网配置继续沿用。 [DeepSeek 费率](https://api-docs.deepseek.com/quick_start/pricing/)
- 发布检查仅使用进程、启动日志、只读健康接口和数据库校验。没有发起付费补测，没有由发布脚本给真人发送消息。真实聊天效果和修正后的质量盲评留待作者使用反馈。

QQ 人格管理入口为 [本机管理台](http://127.0.0.1:8810/admin/)。

## 运行目录与回退

运行根目录为 `~/Library/Application Support/BigFatFishBot-D11/f7b6e9e`。其中 `qq/core` 与 `wechat` 是两个生产库目录。停服一致性备份保存在同一根路径的 `backups/qq-v10` 和 `backups/wechat-v9`。原应用、旧 LaunchAgent 副本和旧数据库仍保留。

1. QQ 可在本机管理台将 VERA 或 TAFFY 回退 Legacy，后续消息生效。继续使用当前 v11 数据库。
2. 微信可将现有 LaunchAgent 的 `CONVERSATION_ENGINE_BY_PERSONA` 中对应角色改为 `legacy`，排空后重新加载同一程序，继续沿用当前 v11 数据库及最新游标。
3. 如必须回退整个二进制，先停止对应服务，另作当前 v11 一致性备份并封存最新凭证、游标、队列和回执。旧服务只能读取其兼容版本的数据库。切换后的聊天和游标需要核对，避免直接用旧快照覆盖；QQ UNKNOWN 回执不得重发。两个渠道可以独立恢复。

[接入与回退设计](../design/D11-sillytavern-integration.md) · [第四轮质量证据与限制](D11-dialogue-round4.md)
