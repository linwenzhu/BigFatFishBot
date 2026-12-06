# VERA 每日文学创作部署与回滚

交付物为 `codex/vera-daily-writer-w1` 的隔离候选。W1 文学实测已暂停，完整 D Skill 暂作工程候选。真实模型、渠道、浏览器及 D16 合并条件见 W3 验收。

## 初次准备

1. 独立审查候选提交和最新 D16 的 Core 生命周期、管理面、供应商管理及适配器契约。合并后重跑专项、实际 SQLite 回滚、Pi Runtime、全量 Python 和 Chromium。部署候选需要重新封存源码 SHA 和构建产物。
2. 使用两个现有权威数据库的一致只读备份做演练，目标目录与正式目录分开，目录和文件权限采用 0700、0600。新版首次打开既有 V11 文件时创建私有 `pre-daily-writing-*.sqlite3` 备份。记录备份定位和权限。
3. 保持 `DAILY_WRITING_PRODUCTION_APPROVED=false`，用合成数据、独立渠道 token 和测试配置在隔离目录测试。迁移前后核对 `PRAGMA user_version`、`PRAGMA integrity_check`、`PRAGMA foreign_key_check`，检查普通聊天和已生成作品、片序、回执在原库中的可见性。
4. 取得上线授权后分别确认创作供应商、币种、最坏费用和请求上限。当前候选只接受登记为 Kimi 官方国际区标准合约的 profile，包含 `kimi-k3.1-pro`、JSON mode、低推理及 768 推理 Token 预留。具体费率以启用时的账户和供应商证据确认。中国区及第三方兼容配置需另行核实端点、计价、支持能力与响应模型 ID，不能继承 W1-R1 的一次性许可。
5. 核对本机私有供应商配置和两个渠道的 `GLOBAL_DAILY_COST_MICROS`。双库共享协调器也必须有正的总费用上限。控制台设置单篇、单用户、全局每日微美元上限及每日请求数。独立部署批准后才将 `DAILY_WRITING_PRODUCTION_APPROVED=true` 放入私有 Core 配置。界面只读模型的配置身份及费率，配置验证不出网。
6. 在控制台按顺序开启创作、验证显示的订阅状态，并由用户本人完成 `/daily-writing on` 与确认和 `/daily-writing model` 与确认。默认 Asia/Shanghai 次日 00:05，原始素材最多 72 小时，作品 30 天。没有足够的授权当日素材时跳过。文集可以经 `/daily-writing list` 和 `/daily-writing read <编号>` 查看。
7. QQ 自动发送需要全局、QQ 渠道、本人 `/daily-writing delivery on` 三项批准。只使用已验证登录账号和被授权的私聊。iLink 当前提供主动取稿。先验收接口受理，再另外核验测试手机收到的文本、顺序和分片。未知回执不作成功结论或重发依据。

## 急停和恢复

先在控制台关闭模块和自动发送，随后取消独立部署开关并让进程排空。用户也可以通过 `/daily-writing delivery off` 停止待发，通过 `/daily-writing off` 撤回并删除本地创作资料。已发出的模型请求和平台已受理的消息可能无法远程撤回。

运营页面只显示授权时间、日期、状态、覆盖计数、错误与费用。日志中仅搜索事件名 `daily_writing_failed`、`daily_material_capture_failed`、`daily_writing_tick_failed`。未知费用保留预留并冻结同一 UTC+8 预算日内尚未发出的请求。未知片段需要查看平台证据，程序不会自动重发。明确拒绝的分片可按原 ID 重试，上限三次。生成任务没有重生成按钮。

## 数据库降级

优先在原权威 SQLite 上回退程序，保留 `user_version=11`、文章、聊天、审计和账本。停机并封存一致备份后，在**两份**数据库各运行一次以下事务。清除原始素材和捕获锚点，重置外部授权，保留已受理分片结果及仍由本人所有的历史文章。禁止从未同步撤回记录的备份恢复订阅。

```sql
PRAGMA foreign_keys=ON;
BEGIN IMMEDIATE;
UPDATE dw_config
   SET revision=revision+1,
       value=json_set(value, '$.enabled', json('false'), '$.delivery', json('false'));
UPDATE dw_subscriptions
   SET model_since=NULL, delivery=0, delivery_since=NULL, revision=lower(hex(randomblob(16)));
DELETE FROM dw_captures;
DELETE FROM dw_material;
DELETE FROM dw_gaps;
UPDATE dw_jobs SET status='unknown', reason='rollback_in_flight' WHERE status='generating';
UPDATE dw_jobs SET status='cancelled', reason='rollback'
 WHERE status IN ('pending', 'delivery_pending', 'delivering');
UPDATE dw_parts
   SET outcome=CASE WHEN outcome='sending' THEN 'unknown' ELSE 'cancelled' END,
       lease=NULL, instance=NULL
 WHERE outcome IN ('ready', 'leased', 'rejected', 'sending');
COMMIT;
PRAGMA foreign_key_check;
PRAGMA integrity_check;
```

随后启动经审查的旧程序和旧适配器。旧版无文学命令，使用旧版的 `/forget` 或角色权限撤回可触发表级级联删除。停留在旧版期间，单独的每日创作删除请求需通过受控离线维护处理。再次升级从关闭态开始，重新核实并取得当事人模型处理和发送许可。代数及授权修订隔离旧作品的模型上下文。若必须从旧备份恢复，在隔离区核对同意、删除及队列状态，在合并撤回记录前保持全部创作和投递停用。SQLite WAL 和旧备份不保证即时物理擦除，应按本机备份保留策略处理。
