# D16 候选发布与回滚方案

本轮只准备方案，不执行正式生产部署。候选目录必须与当前生产目录 `~/Library/Application Support/BigFatFishBot-D14/3614b03` 独立。

## 候选目录

建议：`~/Library/Application Support/BigFatFishBot-D16/<candidate-sha>`，包含独立 `app`、`state`、`roles`、备份和日志；不得直接覆盖 D14 生产目录。

## 依赖与构建

1. 从 `dsh/d16-pi-runtime` 检出候选 commit，保持 Pi Agent Core/AI 1.8.0 固定版本。
2. Python：使用项目现有锁定环境安装；生产式安装使用 `uv pip install --no-deps --force-reinstall .`，不使用 `uv sync` 覆盖生产环境。
3. Worker：在候选 `runtimes/pi` 执行 `npm ci` 安装锁定依赖；执行 `npm run typecheck` 与 `npm test`。该工件没有 build 命令，**直接使用 `runtimes/pi/src/main.ts`**，不依赖未经校验的 `dist`。
4. 确认 `@earendil-works/pi-agent-core` 与 `pi-ai` 固定为 1.8.0；不升级 SDK。
5. Web：`npm --prefix web ci`、`npm --prefix web run build`，确认 `RuntimePanel` 产物更新。
6. 记录候选 commit、Node 绝对路径/版本、Worker 脚本绝对路径、Pi SDK 版本。

## 状态与备份

- 备份目标状态目录（数据库、`agent-runtime.json`、模型选择/Provider 配置文件、角色卡、`reply-delivery.json`），保留原权限。
- 不把旧生产数据库自动覆盖新候选产生的聊天记录；两级回滚均保留新数据。
- 执行只读兼容性检查：数据库迁移版本、角色卡版本、候选配置键；不做不可逆迁移。

## launchctl 切换

- 复制并修改独立候选 plist，使用候选 `app` 和 `state` 路径；不要原地编辑生产 plist。
- **launchd 默认 PATH 不含 `/opt/homebrew/bin`**：候选必须显式设置 `PI_WORKER_COMMAND=/opt/homebrew/bin/node`（或修正 plist PATH），并确认 Worker 脚本绝对路径。
- 先 `bootout` 候选旧实例，再 `bootstrap` 新 plist；记录实际 domain/label。
- 初次部署使用以下候选环境（首轮实际运行仍为 Legacy，但允许管理员后续显式切换）：
  ```text
  AGENT_RUNTIME=legacy
  PI_RUNTIME_ENABLED=true
  PI_WORKER_COMMAND=/opt/homebrew/bin/node
  PI_WORKER_SCRIPT=<候选根目录>/runtimes/pi/src/main.ts
  PI_MAX_CONCURRENT_RUNS=2
  ```
  不得使用相对的 `node`，因为 launchd PATH 不含 `/opt/homebrew/bin`。`PI_RUNTIME_ENABLED=true` 只表示候选具备 Pi 能力，不表示已经执行 Pi；默认运行仍由 `AGENT_RUNTIME=legacy` 决定。

## 健康检查

- Core `/health`、QQ/微信适配器心跳、管理台登录、普通闲聊、人格回复、管理台 Runtime 页。
- 双渠道各做一次真实手机收发验收，确认消息不重复、不串渠道。
- 确认无残留 Pi Worker（Legacy 下不应启动 Node Worker）。
- 确认数据库、角色卡、状态目录权限正确。

## Runtime 切换

1. 管理台确认 QQ/微信均空闲。
2. 显式切换 Pi；`RuntimeControl` 必须对两个渠道执行 `validate(force=True)`，任一失败保持 Legacy。
3. 观察健康、活跃任务、错误、模型/工具 attempt 和费用。
4. 用户确认普通聊天、单工具、双工具、网页证据和最终人格回复后再扩大使用。

## 回滚

- **一级**：管理台切回 Legacy（共享 `agent-runtime.json` 写 legacy）。停止使用 Pi 不等于立即终止空闲 Worker；Worker 可能保持到 Core 正常关闭或下一次显式回收。Core 正常关闭必须回收两个渠道全部 Worker、RPC pending 和 callback task，关闭后断言 PID 消失。
- **二级**：恢复旧生产 app 与旧 launchctl plist，保留候选期间新产生的数据库/聊天记录，不自动用旧备份覆盖。
- 回滚后检查 `/health`、适配器心跳、手机收发、管理台登录；记录回滚时间和实际 commit。

## 禁止

- 不自动恢复过期数据库覆盖新记录。
- 不部署未经批准的真实付费模型，不修改 VERA/TAFFY 人格。
- 不在本轮执行正式生产切换。
