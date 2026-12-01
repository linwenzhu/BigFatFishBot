# D09 · 统一 V2 运行与部署候选

运行边界为一个 FastAPI Core、一个 SQLite、独立的 iLink 与 QQ Adapter。模型、角色、私有剧情、数据和额度在 Core。渠道使用不同令牌及目录。跨平台关联和共享继续暂缓。 [服务操作](D07-qq-integration.md)

Core 持有专用 V2 目录的排他进程锁，QQ 按本机系统用户与登录 QQ 互斥。Adapter 超时内停止任务并退出。渠道以独立状态发送 5 秒心跳，16 秒未收到更新即显示离线；iLink 以至少一个有效轮询会话判断渠道存活。管理台展示数据库版本、期限内任务状态、模型预算、联网消耗、归档待重试、近 512 次本进程成功模型请求 P50/P95。平台 API 受理、用户手机收件、真实账单分别记录。

## 迁移与回滚

1. 使用 `uv run --locked python scripts/migrate-v2.py SOURCE_V2_DIR NEW_EMPTY_V2_DIR` 在专用副本演练。脚本检查标记，通过 SQLite Backup API 处理 WAL，并对业务表记录数、完整性和外键做核对。输出只有统计。
2. 对比脱敏用户权利、角色选择与配额，不手工把不同渠道相同昵称合并。v10 增加恢复任务及审计表。旧 persona 合并工具仍可处理没有 V2 操作记录的数据库。
3. 候选失败时停止候选进程，使用未改动的 v9 原始输入及原程序恢复。可用同一脚本的 `--restore-v9` 参数把原始 v9 复制到新回滚目录。保留最新渠道游标和平台受理证据。含 UNKNOWN 的发送不能为弥补回滚而重发。
4. 正式部署需作者批准。停写后制作最终一致性备份，核对授权和每个渠道仅有一个轮询进程。先使用 `sh scripts/install-v2-candidate.sh /absolute/path/services.json` 安装锁定依赖、构建管理台并生成 macOS 候选配置。按 [D07 管理](D07-qq-integration.md) 分服务启动。Linux 示例位于 [systemd 服务](../../deploy/bigfatfishbot-v2@.service)。

目前互斥以本机相同系统用户的 V2 进程为范围。裸网关客户端、跨主机实例和旧版生产进程仍由运维交接保证排他。上线前需补全服务失败告警、Linux 常驻试验和真人双渠道回归。
