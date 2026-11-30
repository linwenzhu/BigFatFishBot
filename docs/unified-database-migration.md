# 数据库合并与上线演练

执行前分别确认 `main`、合并候选代码、两套进程及三个实际账号的归属。命令在独立工作树运行。以下演练可以在两套服务在线时执行，快照之间的时间差代表演练状态。最终快照应在批准停服且两个实例锁释放后生成。

```sh
uv run --locked python -m bigfatfish.merge \
  "$HOME/Projects/BigFatFishBot/data/bot.sqlite3" \
  "$VERA_HOME/run/wechat/bot.sqlite3" \
  "$VERA_HOME/../integration/new-rehearsal"
```

- 两份源均以只读连接执行 SQLite backup，包含已提交的 WAL。每个备份先运行完整性及外键校验，再迁移工作副本到 v7。
- 保留旧对话归属 default，试运行的角色选择、来源事件、反馈与状态按作用域合并。在数值主键冲突时位移试运行侧并重写外键和状态引用。UUID 碰撞采用确定性源侧新键。发现重叠同源事件或无法自动裁决的独立冲突时整笔回滚，请先评估冲突。
- 同一用户取较严格的状态和两边同意交集。已撤回用户的个人数据留在受限备份，候选库不会重新发布。管理员授权是配置权限，单独核对原配置。申请、封禁和人格访问互不替代。
- 两份独立用量相加，失败与已结算请求按现有预算账本保留。旧 v0 无账本，历史累计使用量作为迁移当天的保守上界，避免绕过额度，当天可能因此较早限流。启用金额限额时传入原配置的 `--prices INPUT OUTPUT`，单位与配置相同。
- 输出目录必须是新建且独立的，已存在时拒绝写入。同一对快照可换新目录重复演练，表计数相等。原库和归档快照各自保留。输出报告只含版本、逐表计数和校验结果。

实际演练从 v0 原库 16 轮和 v6 VERA 库 19 轮保留 35 轮，共 3 位用户。2 人身份重合，无同意冲突，owner 仍为 pending，由原配置里的管理员权限通过审批门禁。候选图保留 81 条近期历史来源关系，原备份完整性校验通过。两份实际源目前无长期记忆和质量反馈样本，相关迁移兼容由独立用例验证。以同一对真实快照复跑得到相同计数和校验。

## 批准后才执行的切换

1. 确认候选合并、角色 JSON 与私有剧情库版本。预先在用户目录的 Projects 下安装独立候选运行环境。macOS 后台路径避开受系统访问控制的 Documents 目录。运行 `uv sync --locked`。在 Linux 使用现有 systemd 指南，数据库、角色目录和凭证须独立配置。
2. 核对两套运行进程分别负责哪些账号。当前原版轮询 friend2，试运行轮询 owner 和 friend1。批准后才向对应 PID 发送 SIGTERM。等待在途消息和 checkpoint 刷新完毕。避免旧服务自动启动，直到决定正式生效或回滚。
3. 从候选工作树调用 `scripts/unified-persona-deploy.py ORIGINAL_DATA TRIAL_DATA PRIVATE_STAGE RUNTIME_DIR ABSOLUTE_CLI --stage-after-approved-stop`。工具先获取两份旧实例锁。若仍运行则拒绝。锁内生成最终一致性库，按实际负责人复制三个凭证及最新游标，并把原合法 owner 写入候选管理员配置。owner 和 friend1 授权使用私有 VERA，friend2 保持 default。脚本不会启动服务。
4. 检查私有 staging 的 `data/bot.sqlite3`、`report.json` 与两份快照。将候选运行数据放至 `RUNTIME_DIR` 这一全新 0700 目录。把审核的 VERA V3 JSON 放入 `roles/`，其对应作者剧情配置放入另一个 0700 的 `plot/`，文件设 0600。保持实验开关关闭，部署前用相同私有目录而非生产库验证配置。备份可留在 staging。
5. 批准后按变更点将候选快进合入 main。先对私有 LaunchAgent 执行 `plutil -lint`，然后 `launchctl bootstrap gui/$(id -u) /private/path/com.bigfatfishbot.unified.ilink.plist`。用 `launchctl print gui/$(id -u)/com.bigfatfishbot.unified.ilink` 和私有日志验证数据库、角色配置、三账号连接及用量。请三个账号各自确认审批、正确角色和消息往返，再做重启验证。
6. 如果启动或权限验证失败，先停止统一进程，等待 checkpoint 确认写完。保留候选库和该次运行日志。将统一过程中已经确认的对应账号游标按需交回旧进程，以防重复消费。之后恢复两套旧进程的原有版本、凭证及旧库。旧库不包含统一期间新写记录，这些留存在候选库，必要时另行批准合并。不得复制游标后并行运行两套服务。

演练模式不带 `--stage-after-approved-stop`，只核对账号归属、可读取的游标、候选库选择并生成 LaunchAgent 草案。本次演练采用此模式。
