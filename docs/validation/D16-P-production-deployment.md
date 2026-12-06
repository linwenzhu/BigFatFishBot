# D16-P 生产切换与 Pi 启用记录

执行时间：2026-12-06 23:45–23:49（Asia/Shanghai）。用户先批准完整 Pi 启用，随后执行生产切换。

## 部署前

- 适配器停止前队列：QQ/iLink pending=0、undelivered=0、uncommitted=0。
- 停适配器 `com.bigfatfishbot.v2.candidate.{qq,ilink}`，再次排空 exit 0。
- 最终一致性备份（SQLite backup API，无 WAL sidecar，权限 0600）：
  `~/Library/Application Support/BigFatFishBot-D16/backups/d4c82c4.../final-20261206-234608/`
  QQ schema 11、users 2/turns 37/inbound 284/outbound 685；iLink schema 11、users 3/turns 37/inbound 41/outbound 92；integrity ok。
- 停旧 Core PID 64201，确认端口 8810 释放、无旧适配器进程。

## 候选启动

- 工件 `d4c82c468ba6fc112ea676eb4995d845bd3496f1`；staging 配置 `...-staging/state`。
- 先以 Legacy 启动候选 Core（PID 96014），health 200；`/v2/admin/models active=deepseek`、`/v2/admin/runtime active=legacy`。
- 启动候选适配器：QQ PID 96081、iLink PID 96085；两库共享 D11 权威数据。
- `/v2/admin/overview`：QQ online=true/accounts=1、iLink online=true/accounts=3、backlog=0、release=d4c82c4。

## Pi 启用

- 通过管理台 `runtime_switch → pi`（confirmation + CSRF）：返回 `{"ok":true,"active":"pi","configured":"pi","effective":"pi"}`。
- `/v2/admin/runtime`：两渠道 active=pi、worker ready、SDK 1.8.0、protocol 1.0、initialized、fallback=false；Worker PID QQ 96130 / iLink 96129。
- 共享运行时选择写入权威状态：`D11/f7b6e9e/qq/core/agent-runtime.json` = `{"active":"pi","previous":"legacy","configured":"pi","effective":"pi"}`。
- 旧适配器已停止，唯一消费者；Core/适配器均为候选进程。

## 回滚

- 一级：管理台切回 Legacy（写同一选择文件），核对新任务 `executed_runtime=legacy`；Worker 空闲，Core 关闭时回收。
- 二级：`launchctl bootout gui/$(id -u) .../com.bigfatfishbot.d16.{qq,ilink,core}.plist`，再 bootstrap 旧 `com.bigfatfishbot.v2.candidate.*.plist`；回滚前需将选择文件切回 legacy。保留最新权威数据，不用旧备份覆盖。

## 待完成

- 手机验收：QQ、微信各一条合成消息；检查收发、实际 Pi 执行、Native 最终回复、receipt、去重与渠道隔离。完成后回填本文件。

## 故障与修复（2026-12-07 00:47）

- 现象：QQ 消息收到 14 字兜底回复，core 日志 `sillytavern_compose_failed error_type=ModelUnavailable engine_stage=browser`。
- 根因：候选工件由 `uv sync --no-dev` 构建，未安装 `sillytavern` extra（playwright），真实 Native 浏览器运行时缺失；不是 DeepSeek 模型故障。
- 修复：候选 venv 执行 `uv sync --locked --no-dev --extra sillytavern`（playwright 1.58.0），校验 `import playwright`，重启候选 Core；`/v2/admin/runtime active=pi`、两渠道在线、backlog=0。
- 构建脚本已改为默认安装 `sillytavern` extra；后续工件不再复现。
- Pi Worker 在重启后按需启动（首个 Pi 任务时拉起）；手机复测待完成。
