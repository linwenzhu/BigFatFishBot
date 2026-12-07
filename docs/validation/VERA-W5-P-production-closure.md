# VERA W5-P 生产收尾

候选分支 `dsh/vera-w5-production`，最终提交 `0acc0542c632d10496a7e0aba22aae0f227d9762`。生产 release `releases/0acc0542`，工件 manifest SHA-256 `87044c8ae9b635e600e7447e50336d23598ff68d5f0b0b606df27e5628195946`。

## 上线内容

- 写作 Skill 新版 **1.1.0**；旧版 1.0.0 保留可回放。
- 管理台手动创作可选择 **Kimi K3.1 Pro / Mistral Large 4**。
- Kimi 使用生产中国区 `kimi-cn`，Mistral 使用独立 `mistral-large-4` profile，`manual_only=true`。
- 两个模型共用原有单篇/单用户/每日 5 元预算；自动创作仍关闭，投递开关保持开启。
- 生成任务冻结所选模型与 Skill 版本；Mistral 需要用户单独发送授权命令。
- 新增 `dw_provider_grants` 加法迁移；旧程序可回滚，新增授权表不影响旧数据。

## 五组真实盲评

使用合成素材，同一次运行各一次 POST；Kimi 中国区直连，AIHubMix Mistral 走本机代理。Codex 此前已产生五篇样稿，本次另以同一 runner 复核 A/B/C/D/E。匿名读本及私有映射在 `~/Documents/ChatGPT/大肥鱼机器人/w5-live-2026-12-07-final/`，未提交 Git。

| 组 | 模型 / Skill | 输入 | 输出(含推理) | 实际费用 USD micros |
|---|---|---|---:|---:|
| A | Kimi 中国区 + 旧 D | 2531 | 504 (311) | 10,748 |
| B | Kimi 中国区 + 新 D 1.1.0 | 1753 | 589 (410) | 10,055 |
| C | Mistral Large 4 + 新 D | 2105 | 1596 (1366) | 9,535 |
| D | Kimi 中国区原生 | 607 | 465 (295) | 6,322 |
| E | Mistral 原生 | 589 | 1153 (944) | 5,621 |
| 合计 | | | | **42,281** |

另有失败/诊断请求：Mistral C 首次 `http_400`、第二次 4,096 上限截断、E 首次 4,096 上限截断；失败请求实际费用合计约 22,568 micros。本轮实际总支出约 **0.065 USD**，低于 0.10 USD 试验上限。E 最终对照临时放宽到 8,192 输出以完成样稿；生产写作仍使用 4,096 上限契约。

## 测试与发布

- 写作专项、模型选择与 W4 回归：34 passed。
- 全量 Python：605 passed / 8 skipped / 21 failed；失败集中在未安装 Pi node 依赖的 worker 测试和本机监听端口限制，不是 W5 写作路径。未以全量通过宣称发布。
- Ruff 通过；候选包含新版和旧版两套 Skill，manifest 546 项校验通过。
- 部署前备份：`releases/0acc0542/backups/{qq,ilink}-bot.sqlite3`。
- 生产 Core 已切换 `0acc0542`；iLink online、backlog 0；Runtime Pi。
- QQ 适配器当前被 LLBot 登录/签名服务拒绝，`onebot_disconnected`、`get_status online != true`，表现为 QQ 渠道 offline；这是 QQ 账号登录态问题，不是本次写作改动。需要重新扫码登录 QQ 小号后恢复。
- 本次未调用生产创作模型、未生成文章、未发送、未开启自动任务；现有用户、授权、素材、文章和任务未删除。
- 回滚：重新 bootstrap `releases/547e440a/launchd/com.bigfatfishbot.w4.core.plist`，保留新库加法迁移和最新数据。
