# D16-P — 真实模型验收与生产发布
基线 d1ad2364967d810234f0da02cf7356abb2ea26b6；分支 dsh/d16-pi-runtime；执行者 DSH。
用户已批准本轮真实模型验收总费用上限 1 USD（1000000 microUSD）。生产切换另设明确批准关卡：本次“批准”按费用批准处理，不自行停机或切换生产。所有任务一次性安排，按关卡顺序执行。禁止扩展 D17/D18、修改人格、绕过授权、预算或供应商协议。

## S221 健康探测修复
agent/bridge.py 的 health_existing 捕获 TimeoutError 并转换 BridgeTimeout，沿用 request 的错误上下文与 pending 清理；不调用 _ensure_ready。保持 PID/generation 锁内及返回后校验。测试真实存活但不响应、锁等待时退出、响应期间身份变化；断言不重启、不泄漏 pending、已完成 run 不被健康失败覆盖。复查授权 watcher 异常是否静默失效；仅修复可复现问题。补充默认预算 HTTP 测试的精确工具执行顺序/次数/参数，以及同一用户字符串跨渠道隔离断言。

## S222 真实模型验收执行器
修改 scripts/d16_pi_provider_acceptance.py，默认 dry-run；--approve-paid 与显式正数 --max-paid-micros 同时存在才允许真实调用，硬上限 1000000。不得创建独立供应商客户端或绕过 ModelBudget。使用实际 Core、Provider、Model Gateway、Pi Worker、Executor、人格引擎及独立临时状态；通过真实消息入口与 receipt 验证。读取当前有效 provider/profile/model_id 和价格，不硬编码密钥，不打印私密聊天、认证信息。缺少可信价格或配置、无法估算最坏请求成本则拒绝付费。所有调用（含失败、重试、Legacy 对照、最终回复）纳入共享累计预算，调用前保守预留，失败不返还；限制输出和输入长度，禁用无预算重试，费用达到限制即停止，报告实际/估算及供应商计费不确定性。提供无网络测试覆盖默认拒绝、超额拒绝、预算耗尽、失败记录、密钥脱敏。

## S223 真实 Provider 验收
优先使用当前生产有效 profile（此前为 AIHubMix mistral-large-3，重新核对）。仅使用隔离候选环境及合成角色/用户，不发送真实用户历史。按顺序执行普通闲聊、calculator 125*0.85=106.25、先 calculator 再 datetime（第二轮须读取前一结果）、实际 web_search 与证据进入最终回复、工具失败/预算限制（危险或付费耗尽场景用 fake）。每项记录 configured/executed runtime、模型 attempt、工具顺序/参数/结果、Token、成本、延迟、receipt、fallback。普通闲聊不启动 Pi；工具任务不得以 Legacy fallback 冒充 Pi 成功。供应商协议不兼容时停止并报告，不自行换模型或扩展预算。

## S224 Legacy/Pi 对照
相同合成输入、角色、模型配置和限额下比较单工具及双工具，预算不足优先 Pi 正确性而不是 A/B。记录实际模型请求、工具成功数、证据正确性、延迟、费用、失败原因；不以少量样本宣称统计优势。禁止同时测试其他付费 Provider。所有真实请求与 S223 共用 1 USD 上限。

## S225 候选构建
独立目录 ~/Library/Application Support/BigFatFishBot-D16/<candidate-sha>，不得覆盖 D14。固定 Python/Node SDK 锁定版本，npm ci、Worker build、Web build、Python 安装使用现有项目命令，保存构建 commit 与依赖清单。显式验证 launchd 可访问 /opt/homebrew/bin/node（先核对实际路径）、Worker dist 和依赖，使用 PI_WORKER_COMMAND 绝对路径。检查 PI_RUNTIME_ENABLED 与 AGENT_RUNTIME 的真实配置语义：候选默认 Legacy，同时应具备通过管理台切换 Pi 的能力；若启用开关是实例化前提，则使用允许 Pi 但默认 Legacy 的配置，不能照搬互相矛盾的配置。隔离端口、数据库、队列、认证和日志，真实生产渠道不得双开。启动候选仅在隔离配置下验证。

## S226 状态迁移与回滚演练
先只读盘点实际 Core/QQ/iLink plist、进程、生产版本、SQLite 位置及 schema、角色、Provider、runtime selection、receipt/outbox/去重状态。对 SQLite 使用一致性备份（backup API 或停写后备份，处理 WAL），保留文件权限。使用合成/脱敏或本机受控副本验证迁移；不上传数据库和密钥。设计单一权威状态目录或可验证双向兼容迁移；在演练中候选产生新消息与 receipt 后恢复旧程序，断言新记录未丢失、未重复、旧版本可读。不可逆 schema 或无法保证无损回滚则阻塞发布。生成逐条可执行的 launchctl 命令和对应 label、plist、路径，注明实际执行前置条件；演练只能针对隔离候选，不能停生产。切换顺序：停止接收/排空任务、停旧适配器及 Core、最终一致性备份/同步、启动新 Core、健康检查、启动新适配器，确认唯一接收实例。回滚反向执行，保留最新权威数据库，不直接恢复过期备份。

## S227 生产切换关卡
S221–226 全部通过后，提交 GitHub 验收报告、实际 commit、剩余风险、预算账本、部署和回滚命令，等待用户明确批准生产部署。未批准不得执行后续生产写操作或重启。批准后严格按 S226 方案切换，默认 Legacy。健康失败、身份错配、重复消费、数据库错误、登录故障立即停止并按演练方案回滚。不得擅自修改角色或 Provider。记录实际运行版本，不以适配器版本代替 Core 版本。

## S228 手机端验收
生产 Legacy 阶段，由用户配合微信和 QQ 各发送一条合成测试消息，检查收发、人格、渠道隔离、登录、receipt、无重复、无 Worker 意外启动。不得未经同意向其他好友发消息。记录脱敏证据；用户未配合则标记待验收。

## S229 管理台 Pi 切换
仅在 Legacy 验收通过且用户同意启用 Pi 后执行。两渠道空闲，强制双 Worker 握手，任一失败保持 Legacy。观察不同 PID、实际 runtime、工具结果、最终回复、费用及日志；先单工具再双工具，真实验收调用仍受本轮总额限制，不足则申请追加而非绕过。普通闲聊仍不进 Pi。验证一级回滚（管理台 Legacy，Worker 退出），再按用户意愿决定最终 runtime。出现异常立即切回 Legacy；必要时执行二级程序回滚。

## S230 交付
运行全量 pytest、Worker 测试、Ruff、TS/Vue typecheck、Vite、Playwright，保留失败和 skip 原因。交付 docs/validation/D16-P-provider-acceptance.md、docs/deployment/D16-P-runbook.md、docs/validation/D16-P-final-report.md（未执行事项标待办）。逐项列 S221–230 状态、测试命令、断言、成本账本、发布/启用批准状态、实际 Core/Worker 版本、回滚证据和阻塞项。提交并推送开发分支，报告 SHA。不得将 dry-run、mock、未执行手机测试或未部署标为真实验收通过。不合并主分支，未经批准不生产发布。
