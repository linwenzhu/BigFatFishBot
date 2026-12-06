# D16-P 生产候选 Runbook（仅准备，不执行）

生产写操作、launchctl 切换、手机验收均未执行；执行前必须得到用户批准。工具位于开发工作树/固定 Git SHA `f14296660d6cdf38ba32cad96c152a68e775ce54`，不复制进冻结 app。

## 固定工件与工具

```bash
SHA=d4c82c468ba6fc112ea676eb4995d845bd3496f1
CAND="$HOME/Library/Application Support/BigFatFishBot-D16/$SHA"
APP="$CAND/app"
STAGE="$CAND-staging"
NODE="/opt/homebrew/bin/node"
TOOLS=/path/to/repo/scripts        # d16_deployment_preflight.py / d16_drain.py
```

工件由 `scripts/d16_build_candidate.sh <sha> <root>` 生成：干净 `git archive` + 锁定依赖 + `MANIFEST.sha256` + `ARTIFACT.json`，只读。

## 预检（只读 + 隔离 Legacy 探测）

```bash
python3 "$TOOLS/d16_deployment_preflight.py" --candidate "$CAND"
# PASS 断言：生产模型 profile=deepseek（当前实际选择）；真实 dual.json 的 QQ/iLink bot.sqlite3（严格只读、v11、integrity/fk ok）
# 唯一备份目录使用 SQLite backup API，integrity/fk/行数一致且无 WAL sidecar
# 生成 $STAGE/state/{services,dual}.json 与 $STAGE/launchd/*.plist，权限 0600/0700
# 隔离复制两个权威库，候选 Core 在 127.0.0.1:18899 启动，/v2/admin/runtime active=legacy
```

## 停止接收与排空（生产执行前逐步确认）

适配器同时承担接收与投递，没有独立“停收”开关；使用有界维护窗口：

```bash
# 1) 停适配器（唯一消费者），Core 保持运行
launchctl bootout gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.qq.plist"
launchctl bootout gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.ilink.plist"
# 2) 排空：轮询权威库 pending/processing、undelivered、uncommitted
python3 "$TOOLS/d16_drain.py" \
  --db "$HOME/Library/Application Support/BigFatFishBot-D11/f7b6e9e/qq/core/bot.sqlite3" \
  --db "$HOME/Library/Application Support/BigFatFishBot-D11/f7b6e9e/wechat/bot.sqlite3" \
  --stop-cmd true --start-cmd true --timeout 120 \
  --output "$STAGE/verify/DRAIN.json"
# 退出码 0 且所有 empty=true 才继续；超时脚本自动重启适配器并返回 1
# 若仍有 ready/sending，必须先重新 bootstrap 适配器投递并重试，禁止跳过
```

## 一致性备份（在适配器停止、排空后，Core 停止前）

备份由 preflight 完成并已核对；生产最终备份使用同一 API：

```bash
python3 "$TOOLS/d16_deployment_preflight.py" --candidate "$CAND" --skip-probe \
  --backup-dir "$HOME/Library/Application Support/BigFatFishBot-D16/backups/$SHA/final"
```

## 切换

```bash
OLD="$HOME/Library/Application Support/BigFatFishBot-D14/3614b03"
# 3) 停旧 Core；确认无写入者
launchctl bootout gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.core.plist"
# 4) 用 $STAGE/state 中的 services.json/dual.json 与 $STAGE/launchd/*.plist 启动候选
launchctl bootstrap gui/$(id -u) "$STAGE/launchd/com.bigfatfishbot.d16.core.plist"
curl --fail --retry 30 --retry-delay 1 http://127.0.0.1:8810/health
# /v2/admin/runtime 必须 active=legacy；候选 env 初始 Legacy、PI_RUNTIME_ENABLED=true
launchctl bootstrap gui/$(id -u) "$STAGE/launchd/com.bigfatfishbot.d16.qq.plist"
launchctl bootstrap gui/$(id -u) "$STAGE/launchd/com.bigfatfishbot.d16.ilink.plist"
# 断言：每渠道唯一进程；无重复消费者；Worker 仅在 Pi 任务时启动
```

## 回滚

一级（不重启）：`/v2/admin/runtime` 切回 Legacy；核对新任务 `executed_runtime=legacy`，Worker 空闲、Core 关闭时回收。

二级（恢复旧服务）：

```bash
launchctl bootout gui/$(id -u) "$STAGE/launchd/com.bigfatfishbot.d16.qq.plist" || true
launchctl bootout gui/$(id -u) "$STAGE/launchd/com.bigfatfishbot.d16.ilink.plist" || true
launchctl bootout gui/$(id -u) "$STAGE/launchd/com.bigfatfishbot.d16.core.plist" || true
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.core.plist"
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.qq.plist"
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.ilink.plist"
```

保留最新权威数据与 receipt；不恢复过期备份覆盖新消息；回滚后核对旧程序可读、无丢失/重复。

## 手机验收（切换批准后）

微信、QQ 各一条合成消息，检查收发、人格、渠道隔离、receipt、去重、无意外 Worker；未经同意不向其他好友发消息。

## 禁止

- 本轮不执行生产命令；不修改生产模型、不启用 Pi、不改人格、不开发 D17/D18。
