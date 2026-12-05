# D14-M 双渠道 Kimi 验收

2026-12-05，北京时间。GitHub D14 与本地基线均为 `1903297`。生产运行 `3614b03`，生产预检时微信三路在线，QQ Adapter 在运行但 OneBot 渠道显示离线。此次开发在独立分支和测试数据中进行。

## 验收范围

- HTTP 模拟使用精确 Kimi 请求包，检查模型目录和型号验证、标准版及兼容供应商参数、结构化回复、缓存与思考计数、截断、超时和预算拦截。
- 双渠道测试覆盖现有权限、Kimi 单独同意和撤回、TAFFY v2 Skill、VERA 结构化回复、可见历史、语料追踪、管理操作确认以及 DeepSeek 回退。
- 实跑 336 项全量 Python 回归。原生 Prompt Manager 在独立本机环境使用固定 SillyTavern 源码，为 TAFFY 和 VERA 分别组装合成聊天，验证最终模型 ID、角色内容、历史、授权资料、工具证据及 VERA JSON 请求。生成端接至 HTTP 测试替身。
- 用实际安装的旧版 `3614b03` 创建并重新读取隔离数据库，核对两代程序共享的 SQLite v11 旧对话数据及完整性。已确认旧版执行 `/forget` 可通过数据库触发器撤回新表授权。
- 6 项 Chromium 浏览器用例通过。模型页用例使用合成 API 响应检查目录验证、切换确认和计量展示，Python 测试直接覆盖鉴权、CSRF、真实管理 API 和双端模型选择。Ruff、TypeScript 与 Vite 构建通过。

## 真实 API 与手机试用

等待专用 Kimi Key 或第三方文档、确切模型地址及价格，以及真实调用预算。正式模型切换单独获批后执行。上线前先复查 QQ 网关实际账号在线，微信及 QQ 各自确认 `/model`、`/model consent kimi` 和一条普通私聊。对照使用相同人格和引擎，继续通过 `/good`、`/bad`、`/rewrite` 留存自愿反馈。会话供应商同意、质量语料同意和手机收件分别核对。

建议的最小连通性测试使用 1 次无真用户数据的合成生成、独立模型目录查询及 `15000` 微美元（0.015 美元）最高预留。使用一段不含思考文本的合成历史，校验返回型号、可见代号和用量。`/models` 查询验证目录和凭证可用性，真实生成及历史兼容单独验收。

```sh
uv run --locked bigfatfish model-probe \
  --env-file /absolute/private/connection.env \
  --max-cost-micros 15000
```

[模型供应商、配置及回退说明](../design/D14-kimi-model-provider.md)
