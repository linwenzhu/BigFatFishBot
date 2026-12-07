# VERA W8 三模式真实盲评（P2）

## 结果

三篇真实作品已生成，匿名顺序为 A/B/C；组别映射只保存在本机私有目录，不在仓库公开，供用户先评分。

- 合成案例：`research/dialogue_quality/w8/cases.json` / `rehearsal-and-joke`
- 6 轮、12 条合成消息
- 未使用真实 QQ/iLink 私聊、生产记忆或用户反馈文章
- 作者模型：Kimi 中国区 `kimi-k3.1-pro`，Skill 1.4.0，第三人称
- 提炼：独立 DeepSeek `deepseek-flash`
- 无重试、无工具、无生产任务、无生产预算占用

## 请求与费用

| 项目 | 次数 | 金额 |
|---|---:|---:|
| 首次失败 Chat（runner 计费换算 bug，已出站） | 1 | 实际用量未保存；保守预留 343,871 microCNY |
| 成功批次：Chat | 1 | 含在下方总额 |
| 成功批次：Memory | 1 | 含在下方总额 |
| 成功批次：Literary 提炼 | 1 | 含在下方总额 |
| 成功批次：Literary 作者 | 1 | 含在下方总额 |
| 成功批次实际总额 | 4 | **336,933 microCNY（¥0.336933）** |

用户额外批准 1 次后，总物理请求 5 次；已知实际 + 首次保守预留 = **680,804 microCNY**，低于 ¥1.20 上限。首次请求的实际供应商账单未保存，故以保守预留计入。

## 交付

- 匿名读本：[anonymous.md](../../research/dialogue_quality/w8/live-2026-12-07/anonymous.md)
- 费用摘要：[cost-summary.json](../../research/dialogue_quality/w8/live-2026-12-07/cost-summary.json)
- 合成提炼包：[literary-material.json](../../research/dialogue_quality/w8/live-2026-12-07/literary-material.json)
- 私有组别映射：本机 `~/Documents/ChatGPT/大肥鱼机器人/w8-live-20261207-230815/private-mapping.json`（未提交，保持盲评）

## 限制

- 未单独保存每次提取/作者的 usage 明细，只保存了成功批次总额；首次失败请求的实际用量缺失，按预留报告。
- 没有用单个案例宣称某种模式普遍最优，也不等同于真实生产私聊效果。
- 本轮未部署、未发送、未启用自动任务。

## 请用户评分

每篇按故事可读性、真实互动辨识度、原创性、人物关系与口吻、情感张力、中文自然、不说教、事实/虚构边界、人称各 0–5 分，共 45 分。评分后再公开组别映射。
