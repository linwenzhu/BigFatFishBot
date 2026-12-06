# W4-R2-A1 创作授权补齐核对

日期：2026-12-07。仅 QQ owner 与 iLink friend1 的 VERA 写作用途。未激活自动任务、未调用模型、未发送消息。

## 授权矩阵

| 项目 | QQ owner | iLink friend1 | 处理 |
| --- | --- | --- | --- |
| 普通聊天 `state/consent` | allowed / 1 | allowed / 1 | 复用 |
| VERA `persona_grants` | 有 | 有 | 复用 |
| 创作订阅 `dw_subscriptions` | 有，v13，policy=4 | 有，v13，policy=4 | 复用 |
| 模型处理 `model_since` | 有 | 有 | 复用 |
| **Kimi 写作端点 `model_consent`（4b85…）** | 缺失 → **已补** | 缺失 → **已补** | 按用户本次明示确认插入当前时间记录 |
| 历史素材授权 | `dw_history` + 私有 allowlist（72h） | 同 | 已登记 |
| 质量语料用于创作 | 用户 2026-12-07 02:05 明确授权 | 用户 2026-12-07 02:12 授权；历史 0 条 | QQ 已导入 338 条；friend1 已开启未来采集 |
| 素材采集 | `capture_enabled=true`、`capture_paused=0` | 同 | 已开启 |
| 手动生成 | `enabled=true`、`manual_since` | 同 | 可用 |
| 手动投递 | `manual_since` + `delivery` 总开关 true | 同 | 可用；非自动 |
| 后台读稿 | `review_since` | 同 | 可用 |
| 自动投递同意 | 未授予（`delivery=0`） | 未授予 | 保持关闭 |
| 留存 | 72h | 72h | 未延长 |
| profile 指纹 / consent revision / generation / 绑定 | 一致 | 一致 | 已核对 |
| `auto_due` | NULL | NULL | 未激活 |

- `dw_config`：`enabled=true`、`capture_enabled=true`、`channels=["qq","ilink"]`、`delivery=true`、`auto_enabled=false`、1 元预算不变。
- 未伪造确认码、未回填历史同意时间、未绕过撤回；补齐的 `model_consent` 是当前时间的新记录。
- 真实后台 API：两用户 `eligible=true`，`manual_since/review_since/model_since` 非空，`dates/preview` 正常；今日 usage 0，任务 0。

## 仍需当事人明确的事项

- 自动投递同意（若未来要开启每日自动推送）。
- 12-06 旧版本素材若要生成，需要可核实的历史 VERA 人物上下文；当前仅 v13 日期可生成。
