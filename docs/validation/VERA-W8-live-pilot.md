# VERA W8 三模式真实盲评（P2）

## 状态：阻塞，未发起付费请求

本机没有独立的文学提炼凭证，因此没有启动三模式真实批次。

- `DAILY_WRITING_EXTRACTOR_FILE`：未配置
- 专用 `literary-extractor.key`：不存在
- 仅存在普通聊天 `DEEPSEEK_API_KEY`
- 按 W8-P1，禁止把普通聊天密钥隐式复用为提炼凭证，也不能用同一密钥通过隔离检查

因此实际付费请求 **0 次**，实际费用 **¥0**，三篇作品 **未生成**。没有用 Mock 作品冒充真实模型作品。

## 合成案例

- 文件：`research/dialogue_quality/w8/cases.json`
- 案例：`rehearsal-and-joke`
- 6 轮、12 条合成消息
- 仅合成资料；未读取、输出或上传任何真实 QQ/iLink 私聊、生产记忆或用户反馈文章

## 预算预检（若补齐专用 Key）

| 阶段 | 次数 | 输入上界 | 输出上界 | 保守费用 |
|---|---:|---:|---:|---:|
| Kimi 中国区作者 | 3 | 16,000/次 | 2,568/次（1,800 可见 + 768 推理） | ¥1.147872 |
| DeepSeek 提炼 | 1 | 12,000 | 1,200（关闭思考） | ¥0.033600 |
| 合计 | 4 | | | **¥1.181472** |

低于已批准 **¥1.20** 上限；未使用生产预算、未占用真实用户日资格。

## 待补齐项

1. 专用 DeepSeek 提取 Key（不得与普通聊天 Key 相同）。
2. `DAILY_WRITING_EXTRACTOR_FILE` 指向 0600 私有 JSON，结构按 W8 报告：
   - `profile: deepseek-literary`
   - endpoint `https://api.deepseek.com/v1`
   - model `deepseek-flash`
   - 关闭思考、JSON、1200 max_tokens、无工具/无重试/无重定向
3. 完成真实请求前的账户费率/模型身份/网关回退核对。
4. 之后运行固定案例，生成 Chat、Memory、Literary 三篇，匿名 A/B/C，最多 4 次 POST。

## 匿名作品

无。未生成、未评价、未声称文学质量已验证。
