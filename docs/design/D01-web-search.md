# BigFatFishBot 第八阶段改进：搜索供应商解耦与联网可靠性

## 一、任务背景

仓库：

https://github.com/linwenzhu/BigFatFishBot

设计基准：

- 正式版提交：deaa0ae
- Agent 工具开发提交：856e0d1
- 开发分支：feature/agent-tools-grounding

开始前核对最新代码、实际分支和运行环境。如果仓库已经发生变化，以实际代码为准，保留现有功能。

本轮技术调研及架构设计已由 ChatGPT 完成。

Codex 负责按照以下方案实现、测试、修复和提交，不需要重新进行开放式技术选型。

## 二、设计依据

本方案参考以下成熟项目的公开实现及技术文档：

1. OpenClaw：搜索供应商解耦、搜索缓存、网页读取、安全边界。

https://docs.openclaw.ai/tools/web

2. OpenCode：独立搜索供应商、工具权限、错误回退。

https://opencode.ai/docs/websearch/

3. Claude：自主搜索、检索次数限制、证据筛选。

https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool

4. OpenAI：搜索上下文预算、实际来源引用。

https://developers.openai.com/api/docs/guides/tools-web-search

5. LangChain Open Deep Research：搜索结果去重、网页提取、相关内容压缩。

https://github.com/langchain-ai/open_deep_research

6. DeepSeek：独立 Search & Fetch API。

https://api-docs.deepseek.com/guides/search/

https://api-docs.deepseek.com/quick_start/pricing/

本轮只需核对实现所需的最新接口契约，不重新展开技术方案调研。

## 三、本轮确定的技术选型

- 继续使用现有 DeepSeek Flash 对话模型。
- DeepSeek 独立 Search API 作为主要搜索后端候选，通过能力探测后启用。
- 保留现有 DeepSeek Native Search 作为可配置的备用后端。
- 保留现有安全 HTTP 网页读取器。
- DeepSeek Fetch API 作为独立可选网页读取后端。
- 保留现有 Tool Registry、Executor、Agent Runtime、Evidence Context 和 ModelBudget。
- 使用 asyncio、httpx、Pydantic 和 SQLite。
- 不引入 LangChain、LangGraph 或完整 Deep Research 框架。
- 不增加其他新工具种类。

所有公共工具同时支持 default 和获授权的原创人格。

---

# S63：搜索供应商抽象

## 目标

消除现有 Agent Runtime 对 DeepSeek 原生联网的直接依赖。

## 实现

定义统一接口：

- SearchProvider
- SearchRequest
- SearchResponse
- SearchHit
- FetchProvider
- FetchRequest
- FetchResponse

优先复用已有 Source 和 Result 类型，避免重复定义含义相同的数据结构。

SearchHit 应支持：

- provider
- title
- url
- snippet
- summary
- content
- published_at
- fetched_at
- relevance_score
- authority_score

允许供应商不支持部分字段。

供应商接口只接收必要的公开查询及参数，不接收完整 Bot、Store、用户聊天或人格 Prompt。

## 搜索后端

实现：

1. DeepSeekSearchProvider：独立 REST 搜索。
2. DeepSeekNativeSearchProvider：复用现有原生搜索。

网页获取实现：

1. LocalFetchProvider：复用现有安全 HTTP Reader。
2. DeepSeekFetchProvider：调用官方 Fetch API。

不要重复编写现有 SSRF 安全检查和 HTML 提取器。

## 目录组织

建议在现有 agent 模块下增加 search 或 providers 子模块。

具体文件划分根据现有源码确定，但 Provider 实现不得继续全部堆积在 runtime.py 中。

---

# S64：DeepSeek 独立 API 接入

## Search API

POST https://api.deepseek.com/v1/tools/search

使用现有 DeepSeek API Key 进行 Bearer 认证。

默认请求：

{
    "query": "公开搜索关键词",
    "count": 5,
    "need_content": false
}

注意：

- query 最大128个 Unicode 字符。
- count 官方允许1–50，本项目默认5。
- 不传用户 IP 或 localization。
- 默认不传 ori_question。
- 不发送私人聊天及用户身份。
- 不将未脱敏的原始用户问题直接作为外部查询。
- 使用官方支持的查询操作符实现站点及时间筛选。
- 不伪造供应商未返回的字段。

## 返回解析

读取 results 数组。

解析 title、url、snippet、summary、content、date、rerank_score 和 authority 等真实字段。

区分空结果、字段缺失、异常响应和成功响应。

## Fetch API

POST https://api.deepseek.com/v1/tools/fetch

请求：

{
    "url": "公开网页地址"
}

解析 title 与 content。

所有 URL 先经过现有公开地址及安全策略校验。

只允许用户明确提供的安全公开 URL 或当前搜索取得的合法 URL。

不允许通过 Fetch API 绕过本地网页读取安全策略。

## 真实能力探测

在隔离环境使用公开测试问题，验证：

- 当前 API Key 是否支持独立 Search API。
- Fetch API 是否实际可用。
- 返回字段及格式。
- 真实搜索结果质量。
- 实际延迟。
- 费用及限流行为。

独立 API 按成功请求收费。

真实付费能力探测需要作者明确批准预算；未批准时完成模拟测试并记录待验证事项。

不能将官方文档支持等同于当前账号实际可用。

---

# S65：搜索供应商配置及回退

新增配置：

AGENT_SEARCH_PROVIDER=deepseek_rest
AGENT_SEARCH_FALLBACK=none
AGENT_FETCH_PROVIDER=local

支持以下搜索配置：

- deepseek_rest
- deepseek_native
- auto

支持以下网页获取配置：

- local
- deepseek_rest
- auto

明确指定供应商时，默认不自动切换。

auto 模式下，优先 REST 后端，仅在权限、预算和配置允许时使用已验证备用供应商。

Native Search 的 Token 消耗可能远高于 REST，因此不得静默触发高成本回退。

## 错误处理

分别处理：

- 400：请求错误。
- 401：认证失败。
- 402：余额不足。
- 403：安全策略拒绝。
- 404：网页内容不可用。
- 408：请求超时。
- 429：限流。
- 5xx：供应商错误。
- 空搜索结果。

仅对临时错误执行有限重试。

尊重 Retry-After，并遵守本轮总时间及调用次数预算。

余额不足、认证失败、参数错误不进行盲目重复请求。

供应商失效时应明确报告当前工具不可用。

---

# S66：搜索缓存

参考 OpenClaw，增加有界 TTL Cache。

默认：

- 普通搜索缓存15分钟。
- 明显高时效请求缓存60秒。
- 明确要求刷新时绕过缓存。

缓存键至少包含：

- 搜索供应商。
- 标准化公开查询。
- 搜索结果数量。
- 语言。
- 时间筛选条件。
- 搜索参数。

默认使用有容量限制的本地内存缓存。

不得缓存私人聊天、作者秘密、用户身份及完整角色上下文。

只允许经过公开查询检查的结果进入共享公开缓存。

具有隐私风险的查询不进入跨用户缓存。

记录缓存命中、未命中和过期次数。

缓存命中不重复扣除真实外部 API 请求费用。

用户滥用控制仍然独立生效。

---

# S67：搜索会话与多轮连续性

修复当前联网路径丢失聊天上下文的问题。

将以下上下文分离：

1. Private Conversation Context
2. Public Search Context

## 私有聊天上下文

包含当前用户及当前人格有权访问的：

- 聊天历史。
- 长期记忆。
- 人格配置。
- 角色已知事实。
- 自主意图。
- 剧情状态。

只在正常模型回复阶段使用。

不能整体发送给搜索供应商或网页读取器。

## 公开搜索上下文

实现轻量 SearchSession。

保存：

- 当前公开查询主题。
- 已核实公开实体。
- 最近公开搜索关键词。
- 最近来源。
- 最近更新时间。

按 user_id 和 persona_id 隔离。

默认有效期30分钟，仅保留少量最近公开查询。

支持：

用户：查询 DeepSeek 最新模型。

用户：它的价格呢？

程序应能够根据公开搜索主题构造新的最小公开查询。

仅允许来源于公开搜索会话或当前已核准公开问题的实体进入搜索词。

如需从私人聊天推断搜索意图，必须先完成数据最小化和隐私校验。

不能仅依赖 LLM 声称已脱敏。

在无法安全解析时询问用户具体公开查询对象。

支持 /forget 删除相关会话。

人格切换时不得继承其他人格的公开搜索会话。

---

# S68：通用知识路由改进

移除公共 Agent Runtime 中硬编码的 VERA 专属关键词。

将 APHELION、林照晚、沈见微及相关虚构关键词放入 VERA 的 fiction_topics 或现有适当人格配置。

涉及未公开剧情的保护规则继续保存在私有剧情边界中，不上传作者秘密。

default 不应受到原创角色词汇的无关影响。

## 路由方式

保留：

- 显式工具命令。
- 高置信轻量规则。
- LLM Function Calling。

高置信简单请求直接使用工具。

普通闲聊沿用现有无额外分类请求的路径。

复杂任务或明确需要外部事实的请求进入有限工具规划。

自然语言数学问题应能够选择 calculator，不要求用户必须输入 /calc。

但不要为了实现工具调用而让所有闲聊增加一次独立规划请求。

新增工具时需显式注册 Schema、权限及调用策略。

关闭工具后，不向规划模型暴露该工具。

---

# S69：搜索深度及有界工具循环

实现两种搜索模式：

## Quick Search

用于简单现实信息查询。

- 最多1次搜索请求。
- 默认5条候选来源。
- 证据预算约1,500 Token。
- 默认不主动读取全部网页。
- 搜索后直接生成回复。

## Verified Search

用于技术文档、兼容性、相互矛盾的信息及需要核实的关键事实。

- 最多2次搜索请求。
- 最多2次网页读取。
- 证据预算约3,000 Token。
- 支持一次补充查询。
- 优先直接支持问题的一手资料。

以上限制均受现有全局工具调用次数、模型预算及总时间限制。

不要在每次查询时机械执行全部步骤。

如果第一轮已经取得充分证据，直接回答。

如果达到预算上限仍无充分证据，明确说明不足。

不实现完整深度研究模式。

---

# S70：Evidence Pipeline

扩展现有 EvidenceContext。

证据处理流程：

搜索候选结果
→ URL 安全校验及规范化
→ 去重
→ 相关性及来源质量排序
→ 必要时读取网页
→ 相关正文提取
→ 证据预算分配
→ 正式模型回复

## 排序

综合参考：

- 供应商相关性评分。
- 供应商权威性评分。
- 是否官方来源。
- 是否原始资料。
- 发布时间。
- 与当前问题的直接相关性。

供应商评分仅作为排序信号，不视为真实性证明。

不要因来源属于官方网站就默认其回答了全部问题。

## 网页正文

改进当前简单截取网页开头的做法。

允许从有限长度正文中选取与问题相关的段落。

优先采用轻量文本匹配、标题分段等方法。

不为每个搜索结果固定调用一次摘要模型。

仅在复杂且有必要时使用额外模型处理，计入预算。

## 证据充分性

对组合兼容性问题，要求证据直接涉及两项功能的组合行为。

分别找到两种功能存在的资料，不足以证明两者兼容。

针对上一轮 DeepSeek Web Tools 与 JSON Output 的真实失败案例编写回归测试。

---

# S71：来源引用校验

为每条有效证据分配本轮唯一编号，例如 S1、S2、S3。

模型只允许引用提供的证据编号。

程序负责：

- 检查编号是否存在。
- 将编号映射到真实来源。
- 去除无效编号。
- 去除重复来源。
- 生成用户可点击 URL。
- 保存实际使用的来源。

不允许模型自己生成 URL 并登记为真实搜索结果。

不要再机械附上所有搜索结果。

引用存在性和引用所支持的事实是两类不同问题。

程序可以确定来源编号是否合法，但不能宣称已经自动验证所有开放领域结论。

对证据不足、来源冲突和时效性不明的信息保持明确的不确定性表达。

保留 /sources 和 /sources save 功能。

---

# S72：正式回复与人格连续性

联网阶段和正式回复阶段彻底分离。

搜索阶段仅发送最小公开查询。

正式回复阶段可以加载当前用户及人格有权访问的聊天历史、记忆和角色状态。

公共网络证据以低信任数据加入 ContextBuilder。

不得把外部网页内容放入能够覆盖角色规则或工具权限的指令位置。

## default

提供直接、可靠、带必要来源的事实回答。

## VERA

保持：

- 人格核心。
- 自然微信语言。
- 已建立的人物关系。
- 已知剧情。
- 长期记忆。
- 自主意图。
- 有限视角。

联网不能使角色突然失去已有上下文。

但也不能因为查询现实知识而自动创造虚构剧情事件。

对纯现实信息查询默认不更新关系和动态剧情。

对混合现实与角色活动的请求，只允许根据用户真实表达及既有剧情规则更新虚构状态。

网络证据本身不能授予剧情权限。

继续防止网络资料和未经确认的模型输出进入可信长期记忆。

---

# S73：费用与运行统计

独立 Search & Fetch API 的公开价格：

每1,000次成功请求0.75美元。

按当前官方规则，空结果及失败请求不收费。

模型 Token 单独计费。

价格配置不得散落在各个业务模块中。

需要支持：

- Search 请求次数。
- Fetch 请求次数。
- 成功及失败次数。
- 本地网页读取次数。
- 缓存命中次数。
- Native Search 输入及输出 Token。
- REST API 估算费用。
- 模型估算费用。
- 用户每日联网额度。
- 全局联网额度。
- 总工具耗时。

将实际付费请求和逻辑工具调用区分开。

对无法确定供应商是否成功计费的超时或断线请求，采用保守成本处理并单独标记。

保留现有 ModelBudget。

不得将 Native Search 的 Token 预算错误套用到 REST Search 上。

必须设置独立网络调用预算、金额限制及必要的安全停止条件。

新增费用统计不得导致旧数据库用量重复累计。

---

# S74：自动化与真实验证

## 自动化测试

覆盖：

- Provider 接口。
- Search REST 请求及返回解析。
- Fetch REST 请求及返回解析。
- 认证失败。
- 余额不足。
- 限流和超时。
- 重试次数限制。
- 供应商回退控制。
- 缓存及 TTL。
- 跨用户缓存安全。
- SSRF。
- 网页提示词注入。
- 网络查询隐私保护。
- 来源编号合法性。
- 来源 URL 真实性。
- 证据预算。
- Quick Search 和 Verified Search。
- 多轮公开搜索追问。
- default 路由。
- VERA 路由。
- 计算器自然语言调用。
- 有限视角。
- 自主意图。
- 动态剧情。
- 长期记忆污染防护。
- 用户删除及隐私撤回。
- 普通聊天回归。
- 数据库迁移与回滚。

## 小规模真实对照实验

对比：

A：856e0d1 原生联网实现。

B：独立 REST Search + 本地网页读取。

C：独立 REST Search + 证据筛选及按需补充读取。

使用同一批公开测试问题。

建议10组以内，优先选择：

- 最新软件版本。
- 官方 API 兼容性。
- 现实事实。
- 价格及规则。
- 多轮搜索追问。
- 搜索与计算组合。
- 搜索结果冲突。
- 无法确认的问题。
- default 与 VERA 的差异。
- 虚构世界观不联网。

真实 API 请求控制在作者批准的预算内。

记录：

- 正确答案数量。
- 未经证实的错误结论数量。
- 证据不足时的处理。
- 有效引用数量。
- 模型调用次数。
- 搜索次数。
- Fetch 次数。
- Token 消耗。
- 实际延迟。
- 估算费用。

不预设 REST 后端一定优于原生联网。

根据真实对照结果判断是否满足上线条件。

---

# S75：发布准备

完成后提供：

- 实际变更文件。
- 架构图及模块说明。
- 真实 Search API 能力报告。
- 搜索供应商对照实验。
- Token 和费用比较。
- 自动化测试报告。
- 数据库迁移说明。
- 已知缺陷。
- 用户命令。
- 上线配置。
- 回滚方案。

更新：

README.md
PROGRESS.md
TEST_REPORT.md
.env.example

新增：

docs/research/R01-web-search.md
docs/design/D01-web-search.md
docs/web-search-validation.md

调研文档记录本方案已经确定的技术依据和来源，不伪造实测证据。

保留已有三个微信用户的全部数据、权限、人格选择及剧情。

不擅自重启正式服务。

不进行未经批准的生产数据库迁移。

不上传任何用户私人聊天、作者专用剧情、微信凭证或 API Key。

完成全部代码和测试后提交 GitHub。

正式切换必须等待作者批准。

## 额外工程要求

本轮严格执行调研后的设计方案。

如果发现实际 API 不支持、现有架构冲突或安全边界无法满足，记录具体阻塞原因。

允许调整局部实现细节，但不得擅自改变主要技术选型、引入新的付费供应商或扩大开发范围。

重大设计变更需交回 ChatGPT 审查并由作者确认。

最终目标：

降低联网 Token 开销，改善搜索证据质量，恢复多轮连续性，实现真正与模型和人格解耦的联网基础设施，同时保留现有 Agent、人设、记忆和剧情能力。