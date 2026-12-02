# R11 上游运行时核查

2026-12-02，macOS ARM64。所有实验均使用独立本地进程及合成文本。模型传输使用本地替身，付费调用 0 次。

| 上游固定提交 | 许可证 | 运行证据 |
| --- | --- | --- |
| [MaiBot 8bcdd66，1.4.9](https://github.com/Mai-with-u/MaiBot/tree/8bcdd666dc6e490b41cadf0dd31532882bdea623) | GPL-3.0 | Python 3.12 启动原生进程。三个上游 Planner 测试文件 49 项通过。VERA、TAFFY 两个独立实例分别触发私聊 Planner 和 Replyer 并输出传输标记。 |
| [SillyTavern 82b64a4，1.19.1](https://github.com/SillyTavern/SillyTavern/tree/82b64a45c34facbc98ff4b9f33c067d3ccab6a17) | AGPL-3.0 | Node.js 26 本机启动。两张角色卡原生导入和组装均通过，模型响应在浏览器拦截。 |
| [SparkCore 3bad156](https://github.com/caoqc4/sparkcore/tree/3bad156fc20e85fca38705dfdac52bb9a2558d62) | AGPL-3.0 | Next.js 16 本机监听。独立 Supabase 应用 58 条迁移后发现 Docker Desktop 对外绑定，已停止临时容器。原生 Humanized Delivery 组件运行 12 例。固定 GEMINI 提供商行为通过请求拦截确认。 |
| [Chat-Haruhi 290bf4a](https://github.com/LC1332/Chat-Haruhi-Suzumiya/tree/290bf4ad22076156083804013012847a77c0646c) | Apache-2.0（2.0 目录源码） | 固定源码检查。 |
| [Agnai 739b1ab](https://github.com/agnaistic/agnai/tree/739b1abf9b8ae1c7d36f4e5aed74f81b36f73039) | AGPL-3.0 | 固定源码检查。 |

## MaiBot

- 私聊由 `PrivateChatScene` 选择私聊防抖、历史作用域及引用策略。Planner 在 `reasoning_engine.py` 组装上下文和允许使用的动作。模型返回 `reply` 工具调用后，`builtin_tool/reply.py` 进入独立 Replyer。人物身份及表达依赖进程全局的 `personality` 配置，因此运行请求间切换全局配置会产生串线风险。此次每个人格一个目录、实例进程和数据库。 [私聊场景](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/src/maisaka/scenes/private/behavior.py) · [Replyer 基类](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/src/chat/replyer/maisaka_generator_base.py)
- 两个实验各捕获 5 次请求。每个人格含 1 次流式 Planner、1 次 Replyer、3 次辅助请求。Planner 暴露 6 个候选工具，测试桩只选择了 `reply`。请求包含本角色身份及本实例前文，隔离观察中没有串入另一实例的测试输入。原生选择器已执行，在少于 10 条本地表达候选时跳过。非空候选检索、向量模式和完整冻结 assistant 历史等价性待验。 [表达选择器](https://github.com/Mai-with-u/MaiBot/blob/8bcdd666dc6e490b41cadf0dd31532882bdea623/src/chat/replyer/maisaka_expression_selector.py)
- 初次执行遭遇沙箱 Unix socket 限制。通过授权回环实验后启动成功。初次模型桩不支持 Planner 的 SSE，收到 400，补齐流式工具调用协议后实际返回文本。长记忆和统计已关闭，模型地址为本机桩。实验保留少量原生提示数据，仅限合成输入。 [模型配置文档](https://docs.maibot.chat/manual/configuration/model-config)

## SparkCore

- `runtime-composition-resolution.ts` 仅在 IM 摘要路径构造 Humanized Delivery packet，内部把检测、策略和表达提示拆开。`runtime-prepared-turn-runner.ts` 是原生文本生成路径。实验由上游检测器读取冻结历史，并执行上游策略及提示注入函数。用一般默认回答策略和状态良好的反馈检测空结果，未经过产品反馈数据库及工作流。 [组合入口](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/apps/web/lib/chat/runtime-composition-resolution.ts) · [生成入口](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/apps/web/lib/chat/runtime-prepared-turn-runner.ts)
- 12 个场景中 9 个识别为 `continue`，2 个为 `sharing`，1 个为 `companionship`。明确要求进入具体故障排查的 S10 被组件识别为陪伴，显式拒绝 S09 被归为继续。这是检测结果，尚不能推断最终模型会怎样回复。
- 完整运行涉及独立 Supabase Auth、PostgREST、数据库迁移、已认证账号、workspace、角色和线程。无数据库时首页及聊天路由均为 500。Supabase CLI 3.5.0 已在独立 Docker 项目完成 58 条迁移。尽管专用 bridge 设置了 127.0.0.1，Docker Desktop 实际把 Gateway 与 PostgreSQL 暂时绑定到所有网卡，发现后已停止全部五个测试容器。此库仅含初始化数据；没有写入实验资料或生产数据。完整对话未验证。 [Supabase 本地部署说明](https://supabase.com/docs/guides/local-development/cli/getting-started)
- 实际调用 SparkCore `generateText`，将请求模型传为 `deepseek-flash` 并设置 `LITELLM_BASE_URL` 为本机无效端口。传输拦截只收到 Gemini 2.5 Flash 的 Google 端点，函数也返回了该模型名；没有发出真实网络请求。上游模型档案解析同样将文本强制为固定模型。此版本不能直接按原方案参加 DeepSeek 四组同模型对照。 [固定模型](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/apps/web/lib/ai/fixed-models.ts) · [文本客户端](https://github.com/caoqc4/sparkcore/blob/3bad156fc20e85fca38705dfdac52bb9a2558d62/apps/web/lib/ai/client.ts)

## SillyTavern

- 浏览器中使用已导入卡调用 `prepareOpenAIMessages`、世界书扫描及 `sendOpenAIRequest`，捕获边界为应用浏览器向同源生成 API 提交的 JSON。两例分别组装 81 和 92 条模型消息，包含角色核心、关系、语气、角色提醒和冻结历史。分别注入 14 和 23 组示例，超出当前基线的实际注入量，正式比较前须校准样例及世界书命中。服务端模型适配器、正式 DeepSeek 和估算 Token 的等价性需要单独验收。角色切换使用浏览器隔离上下文。 [OpenAI 请求组装](https://github.com/SillyTavern/SillyTavern/blob/82b64a45c34facbc98ff4b9f33c067d3ccab6a17/public/scripts/openai.js) · [Prompt Manager](https://github.com/SillyTavern/SillyTavern/blob/82b64a45c34facbc98ff4b9f33c067d3ccab6a17/public/scripts/PromptManager.js)

## 检索与许可

Chat-Haruhi 采用完整场景片段的向量近邻及受预算约束的历史，适合借鉴检索单元。Agnai 将 Prompt 模板、消息拼装、角色及模型适配拆开，适合作为隔离编排参考。两者都未参赛。保留 BigFatFishBot 的权限、有限视角、用户与人格作用域作为唯一可信边界。引入上游代码、部署可访问的衍生服务及重新分发前需逐项审查许可证。本阶段没有导入上游的表达语料或数据库。 [Chat-Haruhi 实现](https://github.com/LC1332/Chat-Haruhi-Suzumiya/blob/290bf4ad22076156083804013012847a77c0646c/ChatHaruhi2.0/ChatHaruhi/ChatHaruhi.py) · [Agnai Prompt 实现](https://github.com/agnaistic/agnai/blob/739b1abf9b8ae1c7d36f4e5aed74f81b36f73039/common/prompt.ts)
