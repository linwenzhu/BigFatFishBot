# D17-R1/R2 — 生产基线同步与 W5/D17 集成收尾

## 0. 目标与执行纪律

用户要求下发最新审查后的任务。D17 已存在六项核心成果，本轮不从零重做；先消除实际生产源码与 GitHub 的差异，再将 D17 合入真实 W5 基线，保留已经上线的写作 Skill 1.1.0 和手动选择 Kimi/Mistral 功能。之前 D17 总任务书继续有效，但其中“W5 保持隔离”的旧基线约束由本任务对已经上线的 W5 功能明确取代。

当前已核实远端 refs：
- codex/d17-reliability = 7065334f27c616147259289363e2322403727531
- dsh/d17-preflight = 69ad3ab40b9ec944ff8e0f86d85bed06bf3d6d52
- dsh/vera-w5-production = eaf0d02ed5d973dce1cd5f825ed8a5f299379b30
- dsh/vera-daily-writing-integration = f1330bdb8285222a16968355355727a73f694deb（本任务提交前）
- main = 39f388bb3c297e35e3b15c5b0f5eee61f6b23055
- 两份现场报告称实际生产为 450ed00b69deb935bbc55888e919be9224a9dbb6；GitHub commit API 查询该 SHA 返回 422 No commit found。此为源码可追溯性阻塞，不直接认定本机代码丢失或报告造假。

参考 docs/validation/D17-reliability-audit.md、D17-dsh-preflight.md、VERA-W5-P-production-closure.md、VERA-W5-model-choice-release.md 和原 D17 总任务书。

执行顺序：DSH R1 → ChatGPT 确认生产基线 → Codex R2 → ChatGPT 审查 → DSH S06/S08/S09 → 最终审查 → 另行批准 D17-P。两端禁止并行改同一核心文件。当前生产继续运行；不启用自动创作，不真实发送、不调用付费模型、不修改现有权限/预算、不删数据、不直接合 main、不切换生产。本轮无需新增人格、Runtime 或模型。

## R101 [DSH/P0] 确认正在运行的真实源码

1. 只读核对 Core 进程、LaunchAgent 实际 ProgramArguments/工作目录、release 路径、工件 manifest、版本元数据、构建来源 Git worktree、远端 URL 及对应 SHA；不能仅从目录名推断版本。核对两个 adapter 与 Core 的实际版本关系、双库 user_version、唯一消费者、健康和 backlog。只报告匿名计数、配置类别及哈希，不输出用户身份、聊天正文、密钥、cookie、登录凭据或私有配置文件。
2. 本机用 git cat-file/git show/git log/git status/git diff 检查报告中 450ed00b 完整 SHA 是否存在、所属分支、父提交、是否包含未提交变更；核对构建树与实际冻结工件对应。区分真实未推送 commit、SHA 记录错误、dirty build、手工改动和报告滞后。若 SHA 已变化，以实际进程证据为准。
3. 若真实生产 commit 存在，先审查其相对 eaf0d02 的差异、所有提交历史与待推送文件（包括秘密扫描及私有数据检查），将可安全发布的精确源码推送独立 dsh/w5-production-baseline 分支，禁止 force push。若原提交包含隐私或凭证，禁止直接推送，先隔离和脱敏并报告风险；需要重建可追溯基线时，从已知父提交以最小可验证源码补丁恢复，标注原始工件与重建 SHA 不相同，并用文件哈希/可重复构建证明对应关系。禁止用空提交冒充 450ed00b，禁止提交 .env、私有模型配置、数据库、备份、实际聊天、编译缓存、私人路径内文件。
4. 从远端重新 fetch 并核实实际可读 commit/tree；验证 GitHub API/链接可访问、与 W5 分支祖先关系正确、实际热修复无遗漏。若未能证明源码对应，明确缺失路径和原因，停止 R2，不让 Codex 猜测生产源码。
5. 交付 docs/validation/D17-R1-production-baseline.md：实际 release、manifest、运行状态、Git 来源、dirty 状态、远端 SHA、相对 W5 差异文件和每项热修复用途、源码与工件核对证据。报告生产配置只读核验（DeepSeek/Pi、VERA v13、Skill1.1.0、Kimi 中国区和 Mistral manual-only、各 ¥5、每日3次、auto off、已有授权和数据保留）；若现场不同记录实际值，不擅改。
6. QQ LLBot 登录失效是独立运营问题：报告具体健康错误和官方登录/扫码恢复步骤，不尝试绕过签名、代用户登录或变更账号。用户完成扫码后可复核在线及 backlog，不发送测试消息。QQ 未恢复不能声称双渠道生产验收通过。

R1 Gate：ChatGPT 确认远端 baseline 可核实且没有遗失实际生产改动后，才开始 R2。DSH 不提前改 D17 核心模块或执行 S06/S08/S09 的实际改动。

## R201 [Codex/P0] 在真实 W5 基线上重新集成 D17

1. 从审核通过的 dsh/w5-production-baseline 精确 SHA 创建 codex/d17-w5-integration。核对 merge-base、双方完整 diff、D17 六项提交 0bf2845/65473d7/aa8f032/4ebe752/86bbf63/7065334，选择能保留历史的合并/逐提交整合策略，写明决策。逐个语义解决冲突，不使用 ours/theirs 一键覆盖。
2. 高风险共享文件：daily_writing/{provider,runtime,planning,material,context,contracts,schema,storage,delivery,admin,skill}.py、database.py、store.py、budget.py、model_provider.py、web/src/DailyWritingPanel.vue、相关 tests。保留真实生产热修复、Mistral 专用 adapter、手动模型选择、双版本 Skill 与 manifest、复制诊断、冻结模型/Skill、独立 dw_provider_grants；同时保留 D17 单次物理请求计量、持久 attempt/CAS、素材 repository、状态机、实际报价、waiting_cooldown、Provider 生命周期、认证与指标。
3. 统一“所选任务模型”而非默认 config.profile：preview、实际 prompt、预算、profile 指纹、独立授权、任务 snapshot、reserve、egress、settle、作品 provenance、后续投递全部针对冻结任务选择。Kimi 为默认/自动模型，Mistral manual-only，不允许自动任务选用 Mistral。Kimi 原有授权不得代替 Mistral 授权，撤回后禁止对应新出站；未授权不得以模型可用或管理台选择代替授权。已生成文章的阅读/投递按各自原始授权与当前用户/代数/绑定规则，不无条件套用当前默认 profile，也不绕过已撤权。授权操作应由所属账号完成，不补签/回溯。
4. 历史素材授权范围与独立外部服务授权分开核验：历史导入/留存许可不等于允许发往任何供应商；验证原有历史范围是否明确覆盖选定处理方和用途，不能把 Kimi 授权隐式扩展到 AIHubMix。若新处理方对历史素材的许可语义不清，拒绝相应出站并给出明确原因，不丢弃原有合法素材，不扩大权限。当前角色/素材来源版本分别保留，Skill 1.1.0 仍为生产写作版本；旧版 1.0.0 可离线回放，不默认降级。
5. 继续使用原生产已核验 Kimi 中国区、Mistral AIHubMix 独立端点、现有费率/FX 配置；逐项核对 FX 时效、币种、缓存/推理/总输出 token、返回实际模型身份和网关回退/结构修复约束，不硬编码未批准费率或改变预算。每次物理 POST 单次独立预留、无隐式重试/redirect；缺失用量、未知身份、超额、截断、网络结果未知保守记账与阻断。实际文章始终经过独立安全与格式检查。
6. 共同预算按单篇、单用户、全局、系统和真实请求数计算，两个模型共用当前 CNY 写作额度且保留美元系统计量，不能因切换模型重复获得额度。冻结快照包括 provider/consent/skill/素材哈希、cutoff 和费率合同；模型切换、授权变更、素材过期、配置变化不得静默改变已排队请求。预检与真实 prepared prompt 一致，选择模型时重新报价；不以固定96K估价。
7. 保留 D17 失败可恢复语义：无实际 egress 的失败可重新预检提交并合理选择模型；已出站未知、已生成、已送出不得自动重试或切模型重生成。保留已有文章、任务和账本；加法迁移必须支持从实际 W5 双库 schema（含 provider grants）升级，而不是只从旧 f1330bd 迁移；回滚实际 W5 时，冻结生成/主动投递直至确认 D17 新状态及账本不会被重放。

## R202 [Codex/P0/P1] 数据代数与历史来源证据专项

审查发现 repository.py:97–104 事件/turn 查询及 208–216 质量语料查询没有显式的数据代数条件，不能仅凭同一 user/persona 或现在的 generation 将旧来源归入新 generation。尚无实际生产恢复事件的证据，必须以源码和合成回归排除风险。

- 阅读 Store.reset/forget、撤权、质量语料撤回、persona revoke、model consent、generation bump、清理触发器实际语义；区分仅重置对话上下文与明确忘记/删除数据的操作，不擅自改变合法保留语义。
- 对每个历史来源建立可验证的 generation/授权时间/来源关联；有原 generation 就严格匹配，有可靠任务/事件 provenance 则验证绑定；旧来源不能证明属于当前 generation 或明确历史授权范围时，标记 uncertain/不可导入，不能直接补写当前 generation。现有合法素材不因缺新增列被无证据删除。撤权、forget、source 删除、质量许可撤回后的旧 dry-run 不得复活内容。核对 D17 repository 对 archive round 和 outbound part 的覆盖证明，部分接受/正文缺失时不将其误认整轮完整或重复删除；不同角色/账号的出站必须排除。
- 复核导入器全局/用户留存、历史授权区间与质量用途；apply 重算时检查当前真实时间、最新角色版本/模型授权、来源合法性；仅有本地 allowlist 不等同于真实好友授权。禁止实际生产补录，所有测试为合成 fixture。
- 测试：reset/forget 后遗留 event/quality 正文、scope/role/version 不匹配、generation 切换、旧授权撤回/新订阅、质量授权撤回、来源删除、跨供应商历史处理许可、部分分片和去重、跨日、重复 apply、历史区间缺口与过期；证明合法旧 VERA 仍可按当前书创作且不泄露不可知剧情。

## R203 [Codex/P1] 双库费用与故障注入

以真实 W5 基线的 schema 创建隔离双库，补足 D17 报告尚未验证的持久化边界。对中央 dw_usage 预留、渠道 job reserve、系统/用户账本 reserve、日资格写入、channel egress_started、central egress_started、实际响应、中央 settle、渠道 settle、文章提交、outbox lease/receipt 逐个注入进程中断/异常，重启恢复并验证：

- 确认未出站才释放额度与重试资格；未知出站保留账本并阻止重复请求。
- 不把部分跨库提交当作原子操作；补偿幂等、结算最多一次，保守冻结有清楚原因及运营查看入口；不删除审计行来通过测试。
- Kimi 与 Mistral 同日并发、两个用户/两渠道竞争全局预算、模型切换、缺失 usage、超预留、授权撤回与发送取消，均不超批准额度或重复出站。
- iLink waiting_cooldown 同 witness 到时可恢复，真正失效才等新消息，次数正确；QQ 真实平台未在线时用 fake adapter 测试，不声称真实送达。
- 采用受控 fake HTTP 与计数器，真实付费/生产发送为0。明确不能证明真实断电的测试边界，不将模拟异常冒充断电。

## R204 [Codex] 核心交付门禁

按 R201/R202/R203 独立提交。全量 Python（含 W5、D17、迁移）、Pi Worker/TS、Ruff/format、Vue typecheck/build、两版 Skill wheel/manifest；逐项说明 646 passed/6 skipped 的历史基线变化，记录本次真实命令、退出码、失败/跳过 nodeid，不能只复制历史报告。合成双模型手动生成测试至少覆盖 QQ/iLink、Mistral 无授权→明确拒绝→合成授权→一次假请求→撤权拒绝、Kimi 不回归、实际费用、未出站恢复、同日防重、旧文章保留。产出 docs/validation/D17-R2-w5-integration.md，含实际基线 SHA、整合策略、修复矩阵、风险与测试证据、候选 SHA、迁移/回滚结论。未解决 P0 不通过。此时仍不部署，交 ChatGPT 审查。

## 后续 [DSH] S06/S08/S09 — 仅核心审查通过后启动

从审核通过的 codex/d17-w5-integration SHA 建 dsh/d17-release，沿用原 D17 总任务书并增加以下约束：
- S06：保留 W5 现有“本次生成模型”选择器及单独 Mistral 授权提示，接入 D17 可恢复任务、实际选用/总数、动态报价/剩余额度、reason_code/允许动作、Skill/模型冻结信息、Runtime 实际路由指标。修复 Element Plus 组件漏注册（包括 ElCheckboxGroup），金额以元/美元输入、后端整数微单位。真实浏览器覆盖两个模型选择、授权与撤权、预检、未出站重试、已有/未知不能重复、配置保存刷新、组件控制台无错误，不能只 typecheck。不得提供伪造好友授权入口。
- S08：冻结候选与真实 W5 基线、锁文件、Native extra、Node、web dist、两版 Skill manifest、部署产物 SHA 对应关系，准备 main 合并计划/PR（不直接合 main）。生产源码和部署一致性作为硬门禁，排除实验/私人数据/维护工具。
- S09：同一候选 SHA 做完整合成双库、迁移及回滚、真实浏览器、Pi/Native 集成、支付/数据/出站故障注入、现有 W5 功能回归。Chromium Mach 权限若无法解决，用实际可运行浏览器环境补足关键路径，逐项记录覆盖与未覆盖；未运行的测试不得标通过。保留当前生产配置、现存数据和授权，零付费、零真实发送。QQ 未恢复需明确区分代码门禁与真实渠道门禁。
- 提交 docs/validation/D17-release-readiness.md 和 PROGRESS/TEST_REPORT，列出所有待批准/未验证事项、候选 manifest、迁移与回滚方案、已有 W5 文章/素材/授权/账本保留证据。最终交 ChatGPT 审查，D17-P 另行批准。

## 最终不通过条件

真实生产源码无法在远端核验；W5 手动 Mistral/Skill 1.1.0 丢失；独立模型授权、预算、历史隐私、冻结快照或幂等回归；未覆盖关键崩溃恢复或真实浏览器操作却宣称通过；未批准切换生产或直接改库；把 QQ 离线描述成双渠道在线；隐瞒测试失败或上传私密材料。任一发生即暂停对应阶段，提交准确阻塞和修复建议。