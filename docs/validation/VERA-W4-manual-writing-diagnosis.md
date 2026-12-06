# W4 手动创作不可用诊断

日期：2026-12-07 01:45。未进行真实付费生成、未发送消息、未激活每日自动任务。

## 实际核对

| 项目 | 结果 |
| --- | --- |
| 人物选择 | QQ owner `c9a324…` = `shen_jianwei`（VERA）；iLink friend1 `03fac0…` = `shen_jianwei`（VERA） |
| `dw_subscriptions` | 两用户各 1 条，`model_policy=4`，`model_since/manual_since/review_since` 已设置 |
| `dw_material` | QQ 0 条；iLink 0 条 |
| `dw_captures` / `dw_coverage` / `dw_gaps` | 0 / 0 / 0 |
| 日期预检（QQ/iLink，今天与 12-06） | `dates=[]`；`count=0`；`reason=material_unavailable` |
| 授权起点 | `eligible_start=1796578778`（2026-12-07 01:39:38 +08） |
| 最近入站 | QQ 01:33:17、iLink 00:49:14，均早于授权起点 |

## 结论：生成按钮禁用原因

管理端按钮当前因 **`material_unavailable`（没有仍在其期限内的授权素材）** 禁用；不是人物、预算、模型或批准问题。

UI 已明确显示：

- 缺少批准 → “生成按钮已禁用：缺少独立部署批准。”
- 模块关闭 → “生成按钮已禁用：创作模块未开启。”
- 素材不足 → “生成按钮已禁用：没有仍在其期限内的授权素材。”
- 已有任务 → “生成按钮已禁用：该日期已有任务。”
- 未授权手动投递 → “推送按钮已禁用：用户未授权手动投递。”
- 投递总开关关闭 → “推送按钮已禁用：文章投递总开关未开启。”

## 已调整

1. 开启 **文章投递总开关**：`config.delivery=true`；`auto_enabled=false` 保持不变。
2. 管理台“自动发送”改名 **“文章投递总开关”**，“自动发送渠道”改名“文章投递渠道”。
3. 素材采集 `capture_enabled=true`、渠道 `["qq","ilink"]`；订阅 `capture_paused=0`。
4. 管理端已显示两个用户，`eligible=true`，`manual_since/review_since` 非空，`auto_due=null`。
5. 未生成文章、未发送消息、`dw_jobs=0`、`dw_usage=0`。

## 后续验证方式

授权起点后尚无新聊天，因此素材库为空。两用户各发一条普通聊天（无需生成指令）后，采集任务应写入 `dw_material`；届时日期预检 `count>0`，生成按钮可用。自动推送仍关闭。
