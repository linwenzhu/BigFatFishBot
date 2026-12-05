# D14-M 模型供应商接入

基线为 `19032976df6a9c65f6e677feb06d47b4e36fe12b`。试验只更换基础模型。Default v1、VERA v6、TAFFY v2、ace-taffy-skill 0.2.10、剧情权限、提示词、回复节奏及 SQLite 作用域沿用 D14。

## 官方接口与第三方兼容

| 项目 | Kimi 官方标准版 |
| --- | --- |
| 端点及目录 | `https://api.moonshot.ai/v1`，Chat Completions，`GET /v1/models`，模型 ID `kimi-k3.1-pro`。使用推理项目 API Key。官方快速开始列出至少充值 1 美元的解锁条件。 |
| 请求 | 常开思考，`reasoning_effort` 支持 `low`、`high`、`max`，本项目默认 `low`。省略 DeepSeek 的 `thinking` 和固定采样参数 `temperature`、`top_p`。 |
| 生成预算 | `max_completion_tokens` 合计含思考和正文。应用在原输出上限外默认预留 768 个思考 Token，也按此额度预留费用。收到 `length` 或缺少可用正文与合法工具调用时走原有失败处理。 |
| 结构化输出 | `response_format.type=json_object` 配合当前剧情和记忆解析。继续由 Core 校验状态提议。 |
| 工具 | Chat Completions 函数工具。仅在同一在途工具循环里回传供应商所需的 `reasoning_content`，并按输入计入请求预留。 |
| 用量 | `completion_tokens` 已含 `reasoning_tokens`。缓存读、写和未缓存输入互斥，缺少字段时按最贵的可能费率估算相应输入。 |

[模型目录](https://platform.kimi.ai/docs/models) · [K3.1 Pro 快速开始](https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart) · [Chat Completions](https://platform.kimi.ai/docs/api/chat) · [结构化输出](https://platform.kimi.ai/docs/guide/response_format) · [API 模型目录](https://platform.kimi.ai/docs/api/list-models)

第三方需在本机指定 `KIMI_API_FLAVOR=compatible`、HTTPS Base URL、购买的确切模型 ID 和四项美元费率 `KIMI_{INPUT,CACHED_INPUT,CACHE_WRITE,OUTPUT}_PRICE_MICROS_PER_MILLION`。兼容配置默认省略思考参数、使用 `max_tokens`、关闭 JSON 请求字段及函数工具。依据实际供应商文档可选 `KIMI_COMPATIBLE_TOKEN_FIELD=max_completion_tokens`、`KIMI_COMPATIBLE_JSON_MODE=true`、`KIMI_COMPATIBLE_TOOLS=true` 或明确设置支持的 `KIMI_REASONING_EFFORT`。若 API 返回带版本后缀的已核实等价 ID，可用 `KIMI_RESPONSE_MODEL_IDS` 的 JSON 数组逐个列出。响应模型不匹配时拒绝该回复，日志和质量语料不会将其标为 Kimi。返回的型号是供应商报告值，第三方模型真实性仍需对应合同或目录证据。

## 共用 Core、隐私和搜索

Core 启动时由 `MODEL_PROVIDER` 装配供应商，默认 `deepseek`。启用管理台切换时，单个 Core 在两端队列空闲后写入同一份 0600 `MODEL_SELECTION_FILE`，同步替换两个渠道的模型及计费。带配置的选择文件在重启后优先于环境中的默认模型。管理台使用已有会话、CSRF、短期确认和审计。浏览器只看到密钥是否存在。管理台连接测试仅查模型目录，批准后才打开 `MODEL_CATALOG_PROBE_ENABLED`；生产切换另用 `MODEL_WEB_SWITCH_ENABLED`。Kimi 切换需要近期目录验证及渠道、总预算。DeepSeek 回退无需 Kimi 在线。

现有同意明确指向 DeepSeek。活跃为 Kimi 时，两端各用户用 `/model consent kimi` 允许当前 Kimi 接收文字及授权上下文。`/model withdraw kimi` 撤回外部处理同意，`/forget` 继续删除本地数据并撤回所有同意。供应商地址变更后重新同意。授权表及匿名模型用量表为 SQLite v11 的新增表，旧表结构、剧情、聊天和记忆保持原位。切换、回退和备份仍应排空队列，不重发已受理或 UNKNOWN。

SillyTavern 固定上游 `82b64a45` 的原生 Prompt Manager 继续组装角色卡、世界书、作者注、近期聊天和授权资料。`custom_model=deepseek-flash` 只是固定的编译与 tokenizer 提示。原生 tokenizer 请求在本地隔离浏览器内拦截，按字节保守计数，生成端点及凭证由 Core 决定。跨轮只恢复可见历史，思考全文只可能进入本轮 Kimi 函数工具回调的临时请求，不进入日志、回复、历史、记忆或质量语料。官方建议回传完整助手消息，只有真实 API 的合成历史验证能确认该终态历史兼容性。模型服务端的缓存及留存遵循其服务政策。

Kimi 活跃时，DeepSeek Native Search 关闭。已批准的独立 DeepSeek REST 搜索与抓取仍可使用独立 DeepSeek Key，公开查询通过既有权限与预算校验。计算、时间、记忆与角色知识保持现有本地路径。Kimi Key 只由 Kimi 适配器使用。

## 费率与发布

2026-12-05 核对的官方标准版美元费率按每百万 Token 计。普通输入 2，缓存读 0.2，默认 5 分钟写入 2，输出 10。写入 Token 按写入费率计算一次，1 小时写入费率为 4，本次不请求该 TTL。失败且没有完整用量时保留预留。计量用原独立渠道和全局账本，切换不会重置当日用量。管理台按模型显示北京时间当日的估算结算与未结预留，供应商账单仍需另核对。上线前需明确批准两端及共享金额上限，尤其是原微信未设金额上限的环境。[官方价格](https://platform.kimi.ai/zh-hans) · [缓存计费](https://platform.kimi.ai/docs/guide/context-caching)

生产上线依次确认账号在线、试验经费、真实兼容性、停服备份和新版发布。生产前只运行合成探测。回退首选管理台切回原已配置 DeepSeek，或排空后把选择文件与 `MODEL_PROVIDER` 恢复为 DeepSeek 并重启统一 Core。保留已有微信绑定、QQ 网关、渠道数据库及最新回执。
