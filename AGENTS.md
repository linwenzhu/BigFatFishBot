# BigFatFishBot 开发约定

- 使用 Python 3.12、uv、SQLite，以模块化单体和渠道适配器实现微信文字私聊。
- 渠道只处理平台传输和身份映射。权限、同意、限流和会话顺序由程序实现。大模型只生成回复和记忆。
- 使用 `uv sync --locked`、`uv run ruff check .`、`uv run ruff format --check .`、`uv run pytest` 验证改动。
- 不提交真实 .env、API Key、登录令牌、运行数据库、备份或聊天记录。日志不得包含消息、身份原始值、URL 查询和凭证。
- 未取得存储同意前，只持久化审批、去重等最少运行元数据。模型上下文严格按渠道账号和发送者隔离。
- 每个阶段更新 PROGRESS.md 并提交 Git。模拟测试和真人微信验收分别记录。
