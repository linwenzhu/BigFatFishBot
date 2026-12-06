# D16-P-R3 — 最终发布收尾
基线 e9f4a03d49d49043a5635393ffbd3e7223469cfd；分支 dsh/d16-pi-runtime；执行者 DSH。
仅关闭剩余阻塞，不扩大架构、不重复已通过的 Mistral/Kimi A/B/C、不修改人格或生产配置。累计报告28次请求、38651 microUSD，原总费用上限1 USD，剩余估算961349 microUSD；Kimi 子授权报告剩余10次。核对实际持久账本及未结算金额。本次发布任务书不授予新增付费或生产部署权限。先执行全部离线任务；D/F 真实付费和搜索费用须经用户明确批准。

## S245 实际修复全局账本（P0，先执行）
R2 报告宣称跨 approval 累计及 overrun 冻结已完成，但基线 scripts/d16_acceptance_ledger.py 未变更，仍按 approval_id 聚合且使用 min(actual,reserved)。必须实际提交源码及新测试，不能只修改报告。
- 固定真实验收账本绝对路径，拒绝付费模式通过 --ledger-file、--no-seed-history、任意 approval_id 创建新额度；测试账本仅允许离线。预登记授权及 provider/profile/model 范围，拒绝未登记或不匹配。导入 Mistral 18次/12265、Kimi 10次/26386 历史费用，核对现存账本避免重复入账，缺失明细保留汇总，不伪造记录。
- 同一 SQLite BEGIN IMMEDIATE 事务检查全局金额及子授权金额/次数，包含所有历史、settled、failed、reserved、overrun。费用上限1000000 microUSD；子授权不得自动扩展。失败、取消、崩溃保留最坏预留。跨进程并发不能超卖。每个实际外部 attempt（含供应商内部重试、最终回复）必须有预留；不能覆盖的重试路径禁用。搜索独立费用亦纳入明确批准的总额约束。
- 取消 min(actual,reserved)：超预留记录真实费用、标记 overrun 并原子冻结后续付费；缺失 usage/不可信费率不按零结算，保留预留并报告。全局冻结不能通过换 approval 解除。
- 新测试覆盖跨 approval/进程、并发、历史幂等导入、任意路径/授权拒绝、实际费用超额且冻结、缺失 usage/费率、失败及取消保留、重试约束。逐项展示断言和实际命令；旧5项测试不能代替新增测试。

## S246 统一真实与离线 HTTP 验收路径（P0）
复用 scripts/d16_core_acceptance.py 的 CoreService/CoreDirectory/FastAPI ASGITransport /v2/messages、任务、回复、receipt 实现，不另造运行时。将 scripts/d16_pi_provider_acceptance.py 真实付费模式接入该路径，Fake Provider 与受授权真实 Provider 使用相同场景断言及 S245 账本；禁止真实模式继续调用 Bot.chat 作为独立验收路径。保留安全 dry-run，默认无网络。独立合成用户/角色/状态/端口，不启动生产消费者、不读取真实聊天历史。
每场景生成独立 scenario_id/user，比较前后 run_id，只读取当前新增 run；A 无新 Pi run，B/C 精确检查工具参数、106.25、顺序规划读取前一结果、datetime 结果、无 fallback、receipt、预算及 attempt。D 检查真实工具来源，F 检查 Native 实际提示词及最终回复。错误/重复工具负控制须真实判失败，必测 FAIL/BLOCKED 返回非零，不以 reply 非空或旧 run 判成功。
使用 Fake Provider 跑全部既有9项 HTTP 场景，新增证明真实模式入口使用同一 HTTP 路径及预算包装的无网络测试；请求/Token/费用耗尽分别验证，禁止超额外部调用。不得为了证明修复再次付费跑 A/B/C。

## S247 完善可执行 Runbook（P0）
更新 docs/deployment/D16-P-runbook.md，不再只替换候选路径。核对本机实际 label/plist/services.json、D11 权威数据库根、D14 app、候选路径；变量明确赋值或安全读取，禁止未解释的 <candidate-...> 占位符。提供逐条可执行命令或受控脚本：预检、停接收、排空 jobs/outbox/receipt、超时中止、停旧适配器/Core、SQLite一致性备份及 WAL、权威状态切换、启动新 Core、health 与版本检查、启动唯一消费者。明确每步退出码及失败回滚分支。不得双开；备份/状态切换在隔离环境实际演练。一级回滚 Legacy，验证新任务不走 Pi；空闲 Worker 可保留但 Core 关闭必须回收。二级恢复旧程序与 plist，保留最新权威数据库，不覆盖新增记录。禁止本轮执行生产命令。

## S248 最终固定工件与复跑回滚（P0）
S245–247 代码完成并提交后，使用确定 SHA 制作独立 git archive/非 editable Python 安装及真实 Web 产物，不能引用可变 worktree。固定 Pi SDK 1.8.0、实际 Node >=22.19、绝对 Worker src/main.ts 路径，最小 launchd PATH 验证双渠道握手、Legacy 默认、Pi 可切换、关闭回收。记录 code SHA、manifest/hash、实际路径、依赖版本；报告提交可晚于代码工件但不得包含未纳入工件的业务改动。
使用该固定工件重新实际运行 scripts/s238_migration_rollback_drill.py，旧程序采用实际 D14 app/venv，受控 QQ/iLink 备份副本，禁止改生产。核对旧→候选→HTTP 新消息/outbox/receipt/dedup→旧读取与重放、完整性、外键、schema及新旧数据保留；不得恢复旧备份覆盖新记录。上轮234项断言是有效演练证据，但工作树存在未提交修改，必须复跑绑定最终工件。报告实际命令、退出码、断言与 SHA，清理副本、不上传私有数据。运行固定候选 smoke、全量 pytest（外部 DATA_DIR）、Worker、Ruff、TS/Vue/Vite、Playwright；真实 Native 专项使用具备 Playwright/Chromium 的项目 venv 单独复跑，不能用 skip 冒充通过。

## S249 Kimi D/F 合并验收（授权关卡）
先提交统一费用申请：实际 Kimi profile/model_id、deepseek_rest 搜索 Provider、每场景最大请求与最坏费用、全局和子授权剩余额度。没有明确批准不执行真实模型或搜索，标 BLOCKED 并继续其他任务。先以离线 Fake Provider 验证新 HTTP runner D/E/F；E 使用故障注入，不浪费真实费用。
获批后优先合并 D 与 F：合成公开资料搜索任务，实际 Pi web_search 调用及可核对来源 URL/证据，真实 SillyTavern PromptManager（已验证1.19.1/revision82b64a4，重新核对）组装、真实 Kimi 最终回复、HTTP receipt。证明证据恰一次、角色/世界书/时间存在、无私有协议、无重复规划、无 fallback，记录模型与搜索分别的实际 attempt/费用/Token、来源、结果及延迟。不要使用 NativePromptFixture 冒充真实 Native，不把模型原生搜索当 Pi 工具。单一场景不能覆盖时在批准预算内分开测试；失败立即记录，禁止自动换 Provider、扩大额度或重复 A/B/C。

## S250 最终签核
新增 docs/validation/D16-P-R3-final-signoff.md，逐项列 S245–250 实际状态、源码链接、测试命令/断言、账本脱敏汇总、固定工件 SHA、回滚复跑证据、可执行 runbook。纠正 R2 对全局账本/overrun 已实现的不实完成声明及200/234断言数量矛盾。明确区分历史报告与本轮复跑、Fake 与真实 Provider、未执行与通过。
部署前硬门槛：S245、S246、S247、S248 与回归全部通过；S249 未获授权或失败，只能提出受限 Legacy 部署申请，不能宣称 Pi 完整验收。用户明确批准生产切换后才能执行，初始 Legacy；QQ/微信手机验收由用户配合，之后另经同意切换 Pi。未经批准不发消息给其他好友、不部署/重启生产、不启用 Pi、不合并主分支。不得开发 D17/D18。提交推送开发分支，给出最终 SHA、工件 SHA、发布申请及具体剩余阻塞；不再以仅列待办或修改完成声明代替执行。