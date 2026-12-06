# R13 模型供应商架构调研

核查日期 2026-12-06（北京时间）。GitHub 的 VERA v11 基线为 `codex/vera-v11` 的 `416eb44a714f7b61e625220254ed6002eed14dea`。本地基线镜像与该提交共享完整树 `20253d8bda6ea924818465f68e8f23345fff7a5a`。生产程序运行 DSH 的 `e959378f23c741f86d7b5bf353104339ea52385f`，生产 VERA v13、TAFFY v2。DSH 的独立修复及生产目录保留。

## S171 生成、搜索和通信

| 基线位置 | 核查结果 | D15 范围 |
|---|---|---|
| `model.py`、`kimi.py` | 共用契约与 DeepSeek HTTP 实现混放。Kimi 独立编码 Token 参数、推理、工具与用量 | 公共类型保留，适配器与传输移入 `providers/` |
| `model_provider.py`、`settings.py` | Kimi 特判，原工厂对未知值走 DeepSeek。两家连接配置固定在环境变量 | 注册入口、私有模型配置、老环境兼容 |
| `budget.py`、`database.py`、`store.py` | 单用户请求和 Token、单渠道与双渠道全局分层。调用、标记和结算从可变模型指针取值。计量缺项保留预留 | 按请求冻结实例和费率，附加非用户级配置和使用量标签 |
| `bot.py`、`unified/service.py` | Kimi 单独授权、撤回确认及质量参数有供应商特判。角色结构化生成、剧情和记忆走同一个预算入口 | 授权及参数记录使用模型元数据，撤回确认泛化 |
| `cli.py`、`unified/cli.py` | 探测、预算要求、双渠道启动分别特判。旧选择文件保存一个供应商名 | 共用配置、选择读写及合成探测 |
| `unified/model_control.py`、`unified/admin.py`、`unified/directory.py` | 两个固定供应商、Kimi 目录门槛、双渠道排队门、管理员确认和审计 | 动态查询、配置级切换、上一个配置指纹、复用队列门和审计 |
| `agent/runtime.py`、`agent/network.py`、`agent/providers.py`、`agent/web.py` | DeepSeek REST Search/Fetch 与原生搜索是独立搜索能力。原生搜索脱离 DeepSeek 生成时无法使用。原流程已经限制为可外发的公开查询 | 保留 REST 条件和费用，Native Search 固定独立的 DeepSeek 传输并使用共同预算 |
| `conversation.py`、`persona/dialogue.py`、`sillytavern_prompt.js` | Legacy 和 SillyTavern 组装后走 Bot 的生成流，JSON 用于角色回复、剧情和记忆，Prompt Manager 中的 DeepSeek 名称只是截获分词请求的编译提示 | 保留组装、短句、剧情和人物规则，TurnBudget 使用同一模型快照 |
| `web/src/ModelPanel.vue` | 固定两家文案、按钮及类型 | 动态配置和能力展示 |
| `channels/`、`unified/channel.py` | iLink 和 OneBot 11 是消息通信协议，无生成供应商分支 | 维持现有通道接口与数据库边界 |

全仓关键字检查中，测试、历史文档、费用配置、公开搜索路由的站点识别以及 SillyTavern 分词编译提示均有供应商名称。保留其独立职责。模型切换按原有双端门和持久任务待发送状态执行。既有独立授权由 `model_consent` 管理，`/forget` 清除其作用域记录。

## 已接入模型的官方资料

- DeepSeek 使用 Chat Completions。现有非推理生成、函数工具、JSON object、命中 Token 和原生搜索协议仍按 D14 处理。旧费率由本机管理员配置。[聊天接口](https://api-docs.deepseek.com/api/create-chat-completion) · [JSON Output](https://api-docs.deepseek.com/guides/json_mode)
- Kimi 保持 D14-M 核实的旧配置和费率。官方低、高、最大推理等级与供应商默认等级需区分，D15 沿用项目明确设为低的策略。[K3.1 Pro 官方模型发布](https://huggingface.co/moonshotai/Kimi-K3.1-Pro) · [D14-M 设计](../design/D14-kimi-model-provider.md)
- Mistral 官方 Chat Completions 的模型字段、工具、结构化响应、返回类型及账户目录可直接使用。目录可能带 alias、能力、最大上下文和归档状态。字符串和 text chunks 进入可见回复，thinking chunks 在适配器内丢弃。[聊天接口](https://docs.mistral.ai/api/endpoint/chat) · [模型目录](https://docs.mistral.ai/api/endpoint/models) · [Chat Completions](https://docs.mistral.ai/inference/conversations/chat-completion) · [函数工具](https://docs.mistral.ai/inference/conversations/function-calling) · [结构化输出](https://docs.mistral.ai/inference/conversations/structured-output) · [推理行为](https://docs.mistral.ai/inference/conversations/reasoning)

| Mistral 模型和固定配置 ID 建议 | 官方请求 ID | 官方推理等级 | 输入 / 缓存读 / 输出（USD 每百万 Token） |
|---|---|---|---|
| Large 4 · `mistral-large4` | `mistral-large-4-0` | `low`、`medium`、`high` | 0.70 / 0.07 / 2.10 |
| Small 4 · `mistral-small4` | `mistral-small-2603` | `none`、`high` | 0.15 / 0.015 / 0.60 |

最终使用的 Large 4 模型卡为 GA 版本。早期公开预览的价格快照不同。官方用量给出缓存读取分项，写入没有独立分项，按未命中的普通输入处理。上下文以模型卡的 1M 和 256K 作为保守值，独立最大输出无统一核实值，按配置上限及上下文合计拦截。[Large 4](https://docs.mistral.ai/models/mistral-large-4-0) · [Small 4](https://docs.mistral.ai/models/model-cards/mistral-small-4-0-26-03) · [官方价格](https://docs.mistral.ai/inference/pricing)

## S185 后续适配路线

以下为接入判断所依据的官方接口，具体模型 ID、地区可用性、能力及账单价格在实施时按账户、版本和服务层重新核对。

| 供应商 | 接入方案与验证重点 | 官方资料 |
|---|---|---|
| GLM | 先以显式 ID 试 Chat Completions。逐模型核实 thinking、JSON、工具、返回 ID 和可用列表。目录若不提供足够能力，补合成测试。确认人民币计费及套餐后再提供美元预算费率 | [智谱快速开始](https://docs.bigmodel.cn/cn/guide/start/quick-start) · [模型文档](https://docs.bigmodel.cn/cn/guide/models/text/glm-4.5) |
| Qwen | Model Studio 同一模型会随区域、工作区和服务层变化。接口相同时可用通用适配器。若 `enable_thinking`、预算或阶梯价有差异，另写参数和费率处理。验证模型、账户区域、缓存价和输入长度区间 | [兼容 Chat](https://www.alibabacloud.com/help/en/model-studio/qwen-api-via-openai-chat-completions) · [模型能力](https://www.alibabacloud.com/help/en/model-studio/models) · [地域和阶梯价](https://www.alibabacloud.com/help/en/model-studio/model-pricing) |
| OpenAI | 先以兼容 Chat Completions 和 `/v1/models` 核对具体模型。若采用 Responses，单独适配内容、工具回合、用量。核实推理款的输出限额和采样参数 | [Chat Completions](https://platform.openai.com/docs/api-reference/chat) · [账户模型](https://platform.openai.com/docs/api-reference/models/list) · [价格](https://platform.openai.com/pricing/) |
| Claude | 原生 Messages 独立适配 system、tool_use、tool_result、thinking 及缓存读写。核对 Models API 与工作区、缓存 TTL 和长上下文费率 | [Messages](https://platform.claude.com/docs/en/api/messages) · [Models](https://platform.claude.com/docs/en/api/models/list) · [价格](https://platform.claude.com/docs/en/about-claude/pricing) |
| Gemini | 先评估 OpenAI 兼容端点。Gemini 原生需要映射 `generateContent`、工具调用、思考预算以及用量和缓存。免费及付费服务的数据处理条款分开审查 | [兼容接口](https://ai.google.dev/gemini-api/docs/openai) · [Gemini 价格和服务层](https://ai.google.dev/gemini-api/docs/pricing) |
| 其他兼容服务 | 按实际服务商、端点和账户审核。成功的 Chat Completions 响应只确认该组合可返回正文，分别验证 JSON、工具、输出截断、用量和计费 | [OpenAI Chat 消息格式](https://platform.openai.com/docs/api-reference/chat) |
| Ollama / 本地模型 | 原生 `/api/tags` 列出已安装模型，以模型详情和运行配置确定上下文。可评估兼容接口或独立本地适配器。D15 私有配置固定 HTTPS 和已知正输入输出价，接入纯本地零费率需定义独立的运行和计量政策 | [Ollama 模型列表](https://docs.ollama.com/api/tags) · [兼容接口](https://docs.ollama.com/api/openai-compatibility) |
