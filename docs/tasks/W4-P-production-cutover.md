# W4-P — 生产部署及 Kimi 凭证复用
执行者 DSH，审查 ChatGPT。用户明确要求 DSH 实际部署生产，授权满足发布门槛后的备份、停启服务、迁移、必要回滚；不等于新增付费生成、第三方聊天资料出站、真实文章发送或每日自动激活授权。生产聊天模型和 Pi Runtime 保持实际现有配置。禁止大规模新开发或重复 W1 文学测试。
集成分支 dsh/vera-daily-writing-integration，当前报告头 f64a4a601e370b8f4e655fa5dfe2fd5d7f237774；工件对应 GitHub 源码树 4c88693f6cb68e7e0df66f39e6d55bb481ac097c，本机快照 17570c8e956effed4cf2f0ca21c06aee8f2f24ad，报告工件 maintenance/vera-w4-candidate-17570c8/app，514项 manifest SHA256 79448df88fb61ab8c8f0ce93f68ed49b34b1c6704bc77f9d5300ddb7c4146107。D16 基线 1e1104d2337bbc4d3c2d8af2e9df6962dfb8329b。现场核对实际绝对路径、Git树、工件及最新 D16；不能以报告代替本机检查。

## P01 上线前门槛
- 核实实际运行 Core、QQ/iLink adapter、Worker、launchctl labels/plists、端口、权威双库、角色目录、模型与 Runtime 选择、账号数及队列。D16 历史报告为 d4c82c4 工件、DeepSeek、Pi、8810，使用 D11 权威数据库；已补装 SillyTavern extra，手机复测待记录。以现场为准，不擅自改变。
- 验证封存候选完整 manifest、锁定依赖、playwright 1.58.0 及真实浏览器可启动、SillyTavern Native 真实离线合成测试、Pi Worker、普通聊天及双渠道。W4 报告37专项通过，集成598通过/10失败/6跳过，10失败与基线一致（端口权限）；浏览器断言未执行。必须在有许可的本机隔离环境补跑端口相关失败和真实后端 Playwright，不把编译成功当浏览器验收。不读取真实用户正文或付费。验证手动日期选择、自动开关、文集权限、默认关闭、回执与 iLink 等待状态。阻塞则先修必要发布问题，重建固定工件、复验并记录，不能强行切换。已有 W4 代码审查中的冷却等待与会话失效区分做专项回归，必要最小修复。
- 用权威数据库的一致备份或合成旧库在隔离目录演练迁移和回滚，完整性/外键/schema11/隐私删除/已有聊天与 receipt 校验；禁止直接在生产试迁移。核对实际 drain 工具与 W4 在途任务计数。不得在运行时修改冻结 app 或复用不匹配工件报告。

## P02 复用已有 Kimi API Key（用户明确希望不再填写）
- W1-R1 已有本机中国区 kimi-k3.1-pro 配置记录。只在本机检查现有 provider 私有配置、环境变量引用、密钥存储及合法访问权限，核实存在性和配置指纹；不得输出、上传、写 Git 或要求用户把 key 贴进对话。优先引用现有密钥来源，若现有程序仅支持私有文件且确需迁移，沿用权限0600/目录0700，避免重复明文副本；不修改普通聊天 profile/active 选择。
- 按 W4 支持的独立 DAILY_WRITING_PROFILES_FILE 配置已有 Kimi 中国区 profile（官方 https://api.moonshot.cn/v1、实际 kimi-k3.1-pro、JSON object、low reasoning、max_tokens、768 reasoning reserve、单次 POST、无重试/工具）。实际配置和已核实的人民币四项费率为准，不从历史报告猜测。核对代理及官方端点限制。现有凭证缺失/无法访问/不适配才向用户说明并请其通过本地安全配置补充；不因独立 profile 默认要求新 key，不擅自生成/更换凭证。
- 离线配置预检不发 API 请求，不能证明 key 当前有效、连通或余额正常。人民币写作额度与系统USD账本保守汇率配置、有效期及依据需要明确授权；未批准费用则写作真实请求上限仍为0或保持总开关关闭。准备可用配置说明，不复用 R1 一次性预算或同意。生产切换可在 Daily Writing 完全禁用时完成；真实创作待单独开通，不阻塞其余安全部署。
- 初始 DAILY_WRITING_PRODUCTION_APPROVED=false、模块 enabled=false、采集及投递关闭、全局 auto_enabled=false、所有用户 auto_due=NULL/未激活，保持既有合法数据与同意，不代替用户确认。验证管理端页面可访问，手动创作功能存在但受开通与预算门槛保护。不要把部署程序等同于已开通写作。

## P03 生产切换
P01 通过才执行。记录旧服务恢复指令、当前健康与配置快照，使用实际权威路径（禁止硬编码误指旧 D14/D16 路径）。保持新创作关闭；按现有 D16 受控排空流程停止接收新任务，保留 delivery/receipt 消费直到两渠道 pending、undelivered、uncommitted 与 writing generating/leased/sending 为零或明确安全终止；unknown 不重发。超时不得强行覆盖，恢复原服务并记录。停旧适配器/Core，确认唯一消费者及无写入者，再 SQLite backup API 做双库最终一致性备份，校验权限、integrity、foreign_keys、schema、必要计数，保存实际路径与配置快照，不创建空源库。
用实际 staging/plist 安装固定候选到独立 release 目录，保持现有数据、角色、模型选择、Runtime、账号绑定和管理凭证引用。启动候选 Core，健康200，核对有效普通聊天模型及 Pi，Native 依赖和 worker 就绪；启动 QQ/iLink adapter，核对账号数量、版本、在线、唯一消费者、队列及普通聊天原状态。验证管理端 Daily Writing 页面和 API、默认自动全关、真实写作请求0/主动发送0，未启用时无额外素材采集。若发现普通聊天异常、数据不一致、Native 故障、凭证权限异常或候选健康失败，执行 P04 回滚。不通过不可宣称上线。

## P04 回滚与验收
失败时先停止新任务及候选出站，确认实际停止服务顺序、无重复消费者，保留最新权威数据库，不以旧备份覆盖新增聊天、回执或撤回记录；按 W4 向后兼容策略在需要时关闭创作配置并清理无效待发、保留有效计量和删除状态，使用已核实兼容的原 D16 release/plists 恢复，核对 health、账号、模型/Runtime、队列、数据完整性。任何不可逆风险先停止并说明。
生产切换后只检查不产生新增费用的状态/页面/离线合成路径，正常已获授权的聊天服务保持原行为。用户手机普通聊天复测、首次 Kimi 创作、friend1 实际发送需明确验收范围及授权（费用、真实聊天传输、接收许可）；不能替用户发送、虚构收到或擅自开启自动推送。iLink 真实窗口及额度未验证，重启后缓存为空需合法新入站。后续建议先手动选择日期生成，再推送已有作品核对手机；自动开关最后由用户决定。

## P05 交付
提交 docs/validation/VERA-W4-production-deployment.md，更新 runbook/PROGRESS/TEST_REPORT。记录实际命令/退出码、测试、固定工件及 manifest、旧/新 release、权威库备份及完整性、真实服务健康/账号数/模型与 Runtime、Daily Writing 开关、Kimi key 复用状态（仅 configured/missing/unverified 等脱敏值）、独立 profile/币种/预算准备状态、真实额外模型调用及文章发送次数、回滚步骤及剩余阻塞。若发布门槛通过，实际完成生产切换，不再只交部署计划；若失败则保持或恢复旧生产，明确原因。提交集成分支，不修改 D16 发布分支或 main。用户仅需在确实缺少凭证、需要费用或用户分项授权/手机验收时参与。