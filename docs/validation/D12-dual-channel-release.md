# D12 TAFFY v2 微信与 QQ 正式发布

2026-12-02，北京时间。作者批准直接上线。两个渠道从 D11 的 `f7b6e9e` 更新到 `0abb6f3a803544d36000b551db522d1d260a1bd2`。TAFFY v2 使用原版 `ace-taffy-skill` 0.2.10（`b29cfec`）。角色配置在两端按字节一致。VERA v6 保持 SillyTavern，Default v1 保持 Legacy。

## 本机发布核验

| 项目 | 实际结果 |
| --- | --- |
| QQ | 先确认无处理中任务和待发段，再退出旧 Adapter 与 Core。新 Core 和 Adapter 使用同一安装版本。原 LLBot 鉴权连接在线，Core 健康接口和管理页均返回 HTTP 200。 |
| 微信 | 旧进程正常退出。新进程使用原有目录和最新游标，三个既有 iLink 绑定均记录成功连接。 |
| SillyTavern | 保留原生固定版本及回环服务。两端的正式 TAFFY 文件分别编译一条合成请求，原生组装都包含观众关系、喵尾执行协议和当前场景。 |
| 数据 | 两库继续使用 SQLite v11。停服后的备份经过完整性及外键核对。上线之后，生产库各 41 张业务表与备份逐表双向比对，结果一致。QQ 保留 2 个用户与 4 条人格授权，微信保留 3 个用户与 5 条人格授权。 |
| 手机验收 | 本次发布未调用付费 DeepSeek，也未发送真人测试消息。真实聊天表现和手机收件仍待体验确认。 |

## 运行位置与回退

- 统一安装位于 `~/Library/Application Support/BigFatFishBot-D12/0abb6f3/app`。QQ Core、QQ Adapter 和微信 LaunchAgent 均指向该程序。共用的原生 SillyTavern 仍沿用 D11 的独立 LaunchAgent。
- SQLite 原路径不变。两个一致性备份及微信的三份绑定和三份游标备份位于 D12 目录的 `backups/`。原微信游标仍位于实时运行目录。
- 语言表现需要回退时，结束在途任务后，将两端角色目录的 TAFFY 文件同步替换为原 v1，再重启对应 QQ Core 和微信 LaunchAgent。保留同一角色 ID 和现有实时数据库。
- 需回退程序时，排空 QQ 并依次卸载 QQ Adapter、QQ Core，同时平滑退出微信。恢复 D12 目录 `prior-plists/` 中的三个旧 LaunchAgent，再按 Core、Adapter、微信的顺序启动。SQLite 版本相同，继续读取当前数据库及最新游标，避免使用旧快照覆盖切换后的消息。保持发送结果不明的回执语义。

[候选测试](TAFFY-v2-skill.md) · [设计及回退](../design/D12-taffy-skill.md)
