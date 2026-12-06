# D16-P 生产候选 Runbook（仅准备，不执行）

以下命令仅用于隔离候选演练；**生产写操作、launchctl 切换和手机验收均未执行**。执行前必须得到用户生产部署批准。

## 固定候选

固定候选：`~/Library/Application Support/BigFatFishBot-D16/c83d9d405e79e86f92af8a75422281ec0c41eb67`。真实目录、非 worktree symlink、只读；代码 SHA `c83d9d4`；已在最小 launchd PATH 完成 47/47 smoke、S238 234 断言和 S241 Native 2 passed。

```bash
CAND="$HOME/Library/Application Support/BigFatFishBot-D16/c83d9d405e79e86f92af8a75422281ec0c41eb67"
APP="$CAND/app"
STATE="$CAND/state"
NODE="/opt/homebrew/bin/node"
WORKER="$APP/runtimes/pi/src/main.ts"
```

预检（只读，生成实际候选 plist；不写生产）：

```bash
$APP/.venv/bin/python "$APP/scripts/d16_deployment_preflight.py" --candidate "$CAND"
# 期望：PREFLIGHT PASS，并生成 $CAND/launchd/com.bigfatfishbot.d16.{core,qq,ilink}.plist
```

候选校验：

```bash
cd "$APP"
uv run --frozen pytest -q
npm --prefix runtimes/pi ci
npm --prefix runtimes/pi run typecheck
npm --prefix runtimes/pi test
npm --prefix web ci
npm --prefix web run typecheck
npm --prefix web run build
```

Worker 无 build 命令，直接使用 `src/main.ts`；Pi SDK 必须为 1.8.0。

## 候选配置

```text
AGENT_RUNTIME=legacy
PI_RUNTIME_ENABLED=true
PI_WORKER_COMMAND=/opt/homebrew/bin/node
PI_WORKER_SCRIPT=$APP/runtimes/pi/src/main.ts
PI_MAX_CONCURRENT_RUNS=2
DATA_DIR=$STATE
```

`PI_RUNTIME_ENABLED=true` 只表示具备切换能力；默认仍 Legacy。共享 `agent-runtime.json` 不得预先写成 Pi。

## 隔离启动（无生产适配器）

```bash
cd "$APP/web"
BFF_E2E_PORT=18881 .venv/bin/python e2e/start_candidate.py
```

该进程只用于候选健康/管理台/Worker 验证；不启动 QQ/iLink 消费者。

## 生产切换命令模板（未执行）

实际 label：`com.bigfatfishbot.v2.candidate.core`、`.qq`、`.ilink`。实际生产根：`$HOME/Library/Application Support/BigFatFishBot-D14/3614b03`。

```bash
OLD="$HOME/Library/Application Support/BigFatFishBot-D14/3614b03"
NEW="$CAND"
PLISTS="$NEW/launchd"
# 1. 停止接收：先停适配器
launchctl bootout gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.qq.plist" || exit 1
launchctl bootout gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.ilink.plist" || exit 1
# 2. 排空：检查 admin overview、tasks、outbox、receipt；超时则重新 bootstrap 旧适配器
# 3. 最终一致性备份：SQLite backup API；保留 WAL；不覆盖旧备份
sqlite3 "$OLD/state/qq/bot.sqlite3" ".backup '$NEW/backups/qq-final.sqlite3'"
sqlite3 "$OLD/state/ilink/bot.sqlite3" ".backup '$NEW/backups/ilink-final.sqlite3'"
# 4. 停止旧 Core
launchctl bootout gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.core.plist" || exit 1
# 5. 候选 services.json/dual.json 已在预检生成；确认只指向 NEW/state 与权威 D11 数据
# 6. 启动候选 Core，等待 /health；失败则执行二级回滚
launchctl bootstrap gui/$(id -u) "$PLISTS/com.bigfatfishbot.d16.core.plist" || exit 1
curl --fail --retry 20 --retry-delay 1 http://127.0.0.1:8810/health || exit 1
# 7. 启动唯一 QQ/iLink 适配器；任何重复实例立即停止
launchctl bootstrap gui/$(id -u) "$PLISTS/com.bigfatfishbot.d16.qq.plist" || exit 1
launchctl bootstrap gui/$(id -u) "$PLISTS/com.bigfatfishbot.d16.ilink.plist" || exit 1
```

每步失败立即停止；不得双开适配器。`launchd` PATH 不含 `/opt/homebrew/bin`，候选必须使用绝对 Node，或显式修正 PATH。

## 健康检查

```bash
curl --fail http://127.0.0.1:8810/health
# 管理台登录；Runtime 页面 configured=Legacy, effective=Legacy
# QQ/iLink 各自合成消息，收发一次，不重复
# Core 关闭后：无 Pi Worker PID、pending RPC 和 callback task
```

## 回滚

一级：

```bash
# 管理台 Runtime 切回 Legacy；或写共享 agent-runtime.json 为 legacy
# 验证新任务 executed_runtime=Legacy；空闲 Worker 可保留，但 Core 关闭必须回收
```

二级：

```bash
launchctl bootout gui/$(id -u) "$PLISTS/com.bigfatfishbot.d16.qq.plist" || true
launchctl bootout gui/$(id -u) "$PLISTS/com.bigfatfishbot.d16.ilink.plist" || true
launchctl bootout gui/$(id -u) "$PLISTS/com.bigfatfishbot.d16.core.plist" || true
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.core.plist" || exit 1
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.qq.plist" || exit 1
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.bigfatfishbot.v2.candidate.ilink.plist" || exit 1
```

保留候选期间最新权威数据库与 receipt，不自动恢复过期备份；回滚后核对无丢失、无重复、旧程序可读。

## 手机验收（生产切换批准后）

- 微信、QQ 各一条合成消息，用户配合发送。
- 检查收发、人格、渠道隔离、登录、receipt、去重、无意外 Worker。
- 未经同意不向其他好友发消息；未完成则标记待验收。

## 禁止

- 本轮不执行上述生产命令。
- 不自动修改模型选择、不启用 Pi、不修改人格、不部署 D17。
