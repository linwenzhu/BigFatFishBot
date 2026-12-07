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

## W4 更新

以上面的历史步骤作为 V11 迁移背景。W4 上线与排空使用独立 D16 集成树，见 [W4 验收](../validation/VERA-W4-validation.md)。

- 中国区 profile 通过 DAILY_WRITING_PROFILES_FILE 传入，复用 Providers 格式及私有凭证引用。官方端点为 https://api.moonshot.cn/v1，配置 Kimi K3.1 Pro、JSON、低推理、max_tokens 和 768 推理预留。填写启用时核实的四项人民币微单位/百万 Token 费率，控制台选择 CNY。普通聊天使用原配置。
- 私有配置需要 DAILY_WRITING_FX_USD_PER_CNY_PPM、含时区的 DAILY_WRITING_FX_VALID_UNTIL 和 DAILY_WRITING_FX_BASIS。以独立批准的保守换算值和可审计依据为准。模型、端点、费率及依据发生变化时重新确认受影响的授权。上线前核验账户计价及实际系统总费用。
- 管理员从指定日期预检发起手动任务。用户需要重新确认模型用途，并分别使用 /daily-writing manual on 和 /daily-writing review on 确认手动投递与后台读稿。未来素材延长使用 /daily-writing retention <小时> <天> 并二次确认。自动发送采用本人同意加逐用户管理开关，默认关闭。
- iLink context 只在适配器内存中，正数 BFF_ILINK_CONTEXT_SECONDS 可缩短 6 小时本地上限。重启、解绑和凭证轮换后等待真实新入站。平台接受、手机收件、实际会话时限和配额各自需要证据。
- D16 排空前关闭创作与发送总开关。排空工具额外查看生成中和已领取/发送中的分片。未知结果不重发。未送达作品仍可从文集读取，额度和去重状态保留。
- 回退原 D16 仍使用权威 SQLite，并先停用所有创作出站。回退到旧 W3 阅读器时，把 dw_config.value 改为严格 W3 可读字段，enabled=false、delivery=false。轮换授权修订，清除 auto_due、manual_since、review_since 和 model_since。清理采集副本与有效待发并保留文章、已受理回执及计量。再次升级保持关闭并重新取得有效授权。用备份恢复前核对撤回记录和旧队列。

## W5 作品叙事人称

QQ 和微信用户在本人会话发送 `/daily-writing pov` 查看偏好。默认第三人称限知，以沈见微为焦点。发送 `/daily-writing pov third`、`/daily-writing pov first`、`/daily-writing pov second` 或 `/daily-writing pov free` 切换。设置按当前渠道账号保存，入队时固定，只影响新安排的作品。Kimi 与 Mistral 使用同一规则。

从当前 W5 集成版本发布纯写作改动时，可为 `scripts/deploy-writing-model-choice.py` 指定 `--keep-profiles` 和实际运行版本的 `--current`。发布流程复用现有模型配置、管理端构建和 Pi 依赖，并在切换前检查渠道与写作队列、备份双库。启动或校验失败时恢复旧 Core。 [验收记录](../validation/VERA-W5-narration.md)
