# D15 Model Provider 架构

## 调用边界

`Core / Legacy / SillyTavern → TurnBudget / ModelBudget → ChatModel / ProviderModel → 已注册适配器`。

`model.py` 保留 `ChatModel`、`Completion`、`ToolCall`、`ModelRates` 及 `ModelUnavailable`。`ProviderModel` 补充配置元数据、能力、账户目录、请求上限和质量记录需要的有效参数。模型消息沿用现有 Chat Completions 形状。适配器转换网络请求，领域层保留聊天、人格、记忆、剧情、分片和工具权限。通用错误分为能力不兼容、超时、限流及上游不可用。输出截断、无正文且无有效工具的响应走已有 `EmptyCompletion` 路径。

| 标识 | 示例 | 语义 |
|---|---|---|
| `adapter_type` | `mistral` | 注册表中的协议适配器 |
| `provider_id` | `mistral-cloud` | 服务实例。一组连接地址、凭证引用及用户授权范围 |
| `model_id` | `mistral-small-2603` | 请求中的上游模型标识 |
| `profile_id` | `mistral-small4` | 一组具体连接、模型、能力、价格与参数，是全局切换单位 |

同一适配器可以提供多条连接、每条连接可以有多个模型。角色、渠道及用户都使用同一个全局活跃配置。请求实际响应 ID 独立记录。私有配置的 DeepSeek、Kimi、Mistral 和通用兼容实现按显式允许列表校验实际 ID。历史 DeepSeek 环境变量保留接收上游版本名的兼容行为。目录命中只代表账户列出配置模型或别名。HTTP 正常响应和真实模型身份需要独立验收，第三方的自报 ID 由运营方确认。

## 能力策略

- 能力默认关闭。配置明确声明 JSON object、JSON Schema、Function Calling、Streaming、Reasoning、Temperature、Top-p、缓存计量、目录、上下文和原生联网搜索。Mistral 两个已知型号取官方文档默认值。未知型号要求管理员显式指定能力和费率。
- 通用兼容适配器仅发送声明支持的采样参数。核心要求的 JSON/工具能力或上下文/输出上限在预算预留及上游调用前检查。VERA 的结构化调用、剧情判断和记忆提取继续使用统一入口。JSON 正文仍走原有角色数据结构校验及既有重试。
- Streaming 字段表示上游协议能力。当前核心沿用一次生成后短消息分片。原生联网搜索继续走单独的 DeepSeek 搜索入口。
- Mistral 使用官方 HTTPS 端点和 `max_tokens`。Large 4 与 Small 4 使用各自推理等级。若配置推理预留，预留和请求上限都计入，输出限额内的推理 Token 计入输出费用。可见正文接受字符串和 text chunks。工具回传仍使用同轮工具 ID 和工具消息。
- Kimi 保留 D14-M 的 Moonshot/兼容模式、额外推理预留和缓存费率。同一在途工具回合可重放必要的推理字段。普通聊天、质量语料、剧情及记忆均只记录可见正文。旧兼容端点若没有声明 JSON mode，D15 在需要结构化能力时会明确拒绝。

## 预算与持久化

每次请求在第一个异步预算步骤前冻结模型对象及 `ModelRates`。TurnBudget 按同一快照做对话级限制。ModelBudget 保留用户请求/Token、渠道费用/请求/Token 的原有阈值，GlobalModelBudget 串行核对两个数据库的合计额度。切换更新共享模型实例指针，现有用量按北京时间日界线累计。

费用采用 USD 微美元每百万 Token。未归因的输入使用最保守的已知费率。推理 Token 为输出子集，避免重复计费。缺少完整用量或网络请求失败时保留预留；有可用量的空回复或截断按量结算。未知费率且有金额阈值时拒绝调用。新增外部实例要求渠道及双渠道合计金额上限均为正。预留以输入保守估算和输出上限为基准，最终差额记入当天余额，供应商账单仍需核验。

新增 SQLite 表 `d15_model_usage` 以账目行 ID 关联 `d14_model_labels`，记录配置及缓存/推理计数，无用户 ID 或消息正文。旧账目按原供应商 ID 作为配置 ID，旧版可继续读取共享预算。两库各自独立计量。

## 供应商授权与搜索

- 新外部服务按 `provider_id + HTTPS 端点` 分作用域，同实例不同模型共享服务授权，改端点须重新授权。既有官方 DeepSeek 继续使用原存储同意。旧 Kimi 沿用 D14-M 的端点授权散列。
- `/model` 查看活跃模型、目标端点和授权状态，`/model status <provider_id>` 查看指定服务。普通存储已同意的用户通过 `/model consent <provider_id>` 单独授权。 `/model withdraw <provider_id>` 可撤回已知服务授权，`/model withdraw all` 撤回全部独立授权，`/forget` 也清理这些记录。撤回推进数据代际并阻止继续送出已撤回作用域的数据。
- 普通回复、历史、记忆及私有人格的上游传输受当前服务授权约束。Core 无自动跨供应商降级。显式切换后每端仍使用自己的授权及数据库。
- 独立 DeepSeek Native Search 和 REST Search/Fetch 沿用 `AGENT_*` 权限、白名单和计量配置。Native 使用专门建立的旧 DeepSeek 连接，共用模型预算，只传通过原有筛选的公开查询。REST 仍有独立 REST 限额。两种搜索都独立于活跃生成模型。

## 配置及切换

[配置示例](../../deploy/d15-model-profiles.example.json)给出 Mistral Large 4 和 Small 4。把文件安装为本机绝对路径，目录 0700、文件和密钥 0600。每个密钥文件只存 API Key，JSON 存绝对引用。配置和密钥不能通过聊天、前端或管理 API 输入。只接受管理员审核的 HTTPS 端点，禁止 URL 凭据、查询参数、片段和网络重定向。

旧 `DEEPSEEK_*`、`KIMI_*` 以及 `MODEL_PROVIDER` 仍读入，旧 `deepseek`、`kimi` 始终是兼容配置 ID。可选 `MODEL_PROFILES_FILE` 加载私有配置，`active_profile` 覆盖默认 DeepSeek。显式的非 DeepSeek `MODEL_PROVIDER` 若与私有文件默认值冲突则启动失败。绝对路径 `MODEL_SELECTION_FILE` 中已保存的合法选择优先。旧文件 `{"provider":"kimi"}` 可以读取。D15 写入活跃和前一配置的指纹，活跃配置端点或模型改变后启动失败并要求人工复核。前一配置变更后不提供快捷回退。未知适配器、配置 ID、重复键、无效费率或活跃配置凭证缺失均拒绝相应启动配置。

管理后台沿用会话、CSRF、确认和审计。开启目录验证和操作开关后先进行账户目录查询，验证成功 10 分钟内允许切换到新配置。未实现目录的兼容服务在完成账户验收后走本机配置和受控重启。切换检查双渠道在途任务、待送分片及费率，原子保存选择后同步更新两端。显式回退走同一门和金额检查，允许回到此前工作配置，即使目录当时不可用。

[Provider 开发和运维指南](D15-provider-development.md)列出文件范围、兼容环境配置、探测、发布前合并和回退顺序。
