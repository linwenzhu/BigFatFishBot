# D15 模型供应商架构验收

核查日期 2026-12-06（北京时间）。上游模型调用全部使用 HTTP Mock 或内存 Fake。Core 管理接口和双渠道收件任务使用本机 ASGI 测试传输及独立临时 SQLite。

| 验收范围 | 用例及证据 | 状态 |
|---|---|---|
| 1–6 旧环境、多个实例及配置校验 | `test_kimi_model.py`、`test_d15_provider_architecture.py`。旧 DeepSeek/Kimi 启动与选择文件、同实例多模型、不同实例同名模型、未知适配器、重复键、错权限、缺密钥和费率 | 离线通过 |
| 7–13 响应身份、能力、参数和计量 | 兼容端点拒绝未授权响应 ID。缺少 JSON/Schema/工具能力、上下文及输出上限在网络前拦截。覆盖 Token 字段、推理、缓存读写、截断、空回复、超时及限流 | 离线通过 |
| 14–16 三层预算 | 既有用例验证单用户、渠道和合计限制。D15 用例验证运行中切换模型与更换费率时仍以旧快照结算。双渠道切换后保留今日额度 | 离线通过 |
| 17–19 授权和回退 | 独立实例未授权拒绝出站，双端分别同意或撤回，`/forget` 清理，管理员显式回到 DeepSeek。目录验证或连接失败无自动跨供应商重试 | 离线通过 |
| 20–22 引擎和人格 | Mistral Mock 经 SillyTavern 引擎接收合成 Native 输出，原生不可用时转 Legacy。Default、VERA、TAFFY 均经 Mistral Mock 生成，通过既有微信及 QQ 消息任务提交、分片受理与归档 | 离线通过。浏览器原生组装待验 |
| 23–25 管理、选择恢复及扩展 | 会话、CSRF、确认、目录验证、双向原子切换、重启恢复及动态后台元数据。无网络 Fake 走 Core、预算、授权、管理切换和渠道通路。Vue 完成类型及构建检查 | 离线通过。Chromium E2E 受环境阻塞 |
| S186 Mistral | 官方唯一路径 Mock、账户别名和能力、中文多轮、JSON、工具回传、正文分块、思考不入库、费率、超时、限流、双渠道授权及显式回退 | 离线通过。真实账户与账单待验 |

## 实际验证结果

| 验证 | 实际结果 |
|---|---|
| 全量 Python | 332 项通过、11 项失败、2 项跳过。 共 10 项需要绑定本机 TCP 端口，因沙箱拒绝失败。另 1 项为 VERA v11 基线角色卡标注的有效版本为 11、嵌套展示文本仍为 10，在未改动的基线存档中单独复现。两项既有 Kimi 原生浏览器测试缺少隔离的固定版本 SillyTavern，按测试条件跳过 |
| D15 专项 | 13 项专项通过，包括 Mistral Native 输出替身及 Legacy 回退；合并兼容回归另 1 项通过 |
| Ruff | 检查及格式通过 |
| TypeScript、Vite | `npm run typecheck`、`npm run build` 通过 |
| Playwright Chromium | 执行 `npm test`。候选服务启动和初始化成功，监听 `127.0.0.1:18734` 时被环境拒绝，测试页面未运行 |
| uv 环境 | `uv sync --locked --offline --extra sillytavern` 解析锁成功，临时缓存缺 cryptography wheel。离线 Python 回归复用已有的 Python 3.12 项目环境 |
| 外部 API、生产切换、真实手机送达 | 待获批验收。本轮仅合成数据与离线运行 |

## 审查及发布前缺口

1. 本地开发基线的树与 GitHub VERA v11 文件一致，提交对象不同。生产是 DSH 后续提交及 VERA v13。发布候选必须在获准的生产代码基线上重新整合，复用独立的角色文件，复跑全量、浏览器及双端验证。
2. 取得试验预算和私有凭证后，在独立账户与配置上核实各服务真实模型、别名、协议、权限、地区和账单。目录响应只反映上游自报信息。Mistral 思考取决于模式及实际模型，推理计数取决于上游用量字段。
3. 通用兼容端点的模型能力和费率由管理员核实设置。仅支持纯文本的端点遇到要求结构化的角色流程将报能力不兼容。阶梯价、实际模型账单、第三方用量缺失、供应商的存储条款和本地零费率均待各服务独立验收。
4. 现有预算以保守 Token 估算预留。缺用量保留预留，费用估算用于应用限额及对账。生产集中切换与回退见 [开发和运维指南](../design/D15-provider-development.md)。

[研究与源码路径](../research/R13-model-provider-architecture.md) · [设计](../design/D15-provider-architecture.md)

## 生产整合与发布（DSH，2026-12-06）

- 生产基线为时间感知热修 `2872f14`；Codex 分支 `385b637` 已合并该基线。部署分支追加 `e36119c`，仅修正仓库 VERA v11 源卡的 `profile.identity.version` 10→11（测试基线；生产角色 v13 未改）。
- 本机全量：**364 passed, 2 skipped**；Ruff lint/format 通过；`npm ci` + `vite build` 通过。
- 生产 `core.env` 下 `ModelControl` 的 active 为 `deepseek`，模型 `deepseek-flash`，费率 300,000 / 1,200,000 微美元每百万 Token；无需新增环境变量。`validate_active` 在 QQ 300k 金额上限下通过。
- 两端生产 DB 副本执行新代码：新增 `d14_model_labels`、`d15_model_usage`、`model_consent`，`turns` 数量不变（QQ 47、微信 49）。
- 生产发布 `e36119c0…`：原地更新 app/src、重装包、替换 web/dist、更新 release；重启 Core/QQ/iLink。管理台 release 一致，双渠道在线、积压 0，VERA v13 正常。
- 模型面板：active=deepseek、key/budget ready；Kimi 未配置；`can_switch=false`。限流保持 QQ `[500,1M,300k]`、微信 `[2500,5M,0]`。
- 回滚：恢复 `state/backups/pre-provider-20261206-155057/` 的 app/src、site-packages、web/dist、services/dual 后重启 Core；新增表可保留。真实模型、Mistral/Kimi 账户和手机送达仍未验证。

## AIHubMix / Mistral 上线与故障修复（DSH，2026-12-06 16:18–16:46）

- 生产新增 AIHubMix `mistral-large-3`（`https://aihubmix.com/v1`，256K，$0.5/M 入、$1.5/M 出），通过本机回环代理 `127.0.0.1:7890` 访问；当前 active 为 `mistral-large-3`，previous 为 DeepSeek。
- 兼容供应商新增：`Connection.proxy` 仅允许本机回环 HTTP(S)；`CompatibleProvider` 使用独立 `httpx.AsyncClient(proxy=...)`；瞬时 5xx/传输失败重试一次。
- 故障 1：AIHubMix 返回 **422 `extra_forbidden`**，拒绝消息的 `name` 字段（SillyTavern 示例消息 `example_user`）。修复：发送前剥离每条消息的 `name`，新增回归测试。
- 故障 2：QQ 费用达到 299,429/300,000 后提示“模型已达上限”。处理：QQ 300k→1,000,000、共享 1,000,000→2,000,000 微美元/日；额度调整属于生产费用决策。
- 故障 3：AIHubMix 偶发约 79 秒无响应，旧请求 `CancelledError`；将 provider timeout 90→45 秒并保留一次重试。
- 故障 4：VERA `sillytavern_compose_failed MissingPromptFields / mandatory_fields`。修复：`native_limit` 不再扣除私有 packet，完整预算交给 SillyTavern，历史由后续裁剪处理。
- 发布序列：`53933b8`（代理）→`5422b15`（重试）→`7cbcc75`/`a80d0e2`（诊断）→`6cf2e08`（name）→`687b453`（native budget，当前）。
- 验证：全量 **366 passed, 2 skipped**；AIHubMix 目录 657 项含 `mistral-large-3`；最小 completion 与带 `name` 的合成请求均返回 `OK`；双渠道在线、积压 0；VERA v13。
- 说明：本机直连 AIHubMix 被网络阻断，必须保留 7890 代理；未做真实付费 A/B 和手机送达验收。
