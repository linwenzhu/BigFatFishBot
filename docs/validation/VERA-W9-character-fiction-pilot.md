# VERA W9 CP 同人文学 A/B/C 预检

## 基线

- 分支：`dsh/vera-w9-character-fiction`
- 基线：W8 `9e6e3cbb40d70c3d26c64c5256b64b863760733f`
- 复用素材：`research/dialogue_quality/w8/live-2026-12-07/literary-material.json`
- 素材 SHA-256：`ca8744615a9c3cc77b52fa157a19ce0101156f4e67420d043457c83fa2689318`
- 不重新提炼、不调用 DeepSeek、不使用真实聊天、不测试 Mistral

## 三组变量

| 组 | Kimi | 写作 Skill |
|---|---|---|
| A | `kimi-k3.1-pro` | 无 Skill（RAW 任务 + Literary 材料 + 边界 + JSON） |
| B | `kimi-k3.1-pro` | 现有 1.4.0 完整 Skill |
| C | `kimi-k3.1-pro` | 新候选 1.5.0 完整 Skill |

三组共用同一合成人物书、同一文学包、日期 2026-12-07、第三人称、2568 计费输出上限和 JSON 契约；唯一变量是写作 Skill。

## 静态预检

```text
A input_bound  = 2,992  reserved = 213,520 microCNY
B input_bound  = 13,387 reserved = 348,655 microCNY
C input_bound  = 11,442 reserved = 323,370 microCNY
合计预留        = 885,545 microCNY < 1,200,000
```

完整结果：[preflight.json](../../research/dialogue_quality/w9/preflight.json)

## Skill 1.5.0

- 版本：1.5.0
- bundle：`vera-daily-writer-w9-character-fiction`
- 7 项文件，manifest 完整
- 核心改为角色中心 CP 同人：人物魅力、独特互动、情感余波优先；工作流程/道具可舍弃；不强制恋爱升级、说教、反转或象征物
- 旧 1.0–1.4 完整保留；生产默认仍为 1.4.0，本任务不上线

## 实验 runner

`scripts/vera_w9_character_pilot.py`

- 默认只输出静态预检
- 真实运行必须显式设置 `W9_APPROVED=yes` 并使用 `--live --out <私有目录>`
- 每次出站前持久化 attempt/预留；响应后先保存 usage、模型身份、finish_reason、实际费用再解析作品
- 无 transport retry、无 redirect、无工具、无 fallback
- 费用按人民币微单位整数计算，三组硬上限 1,200,000

## 当前状态

- 真实请求：**0**
- 实际费用：**0**
- 匿名作品：**未生成**（等费用批准）
- 未部署、未发送、未改生产预算/授权/默认模式

## 待用户批准

需要明确批准：

```text
W9 实验预算 ¥1.20，最多 3 次 Kimi 请求
```

批准后执行 A/B/C 三组，生成匿名读本供评价；评分前不公开组别映射。

## W8 未解决门禁

W8 的浏览器覆盖、隔离双库迁移/回滚和正式发布审查仍未完成；本任务不执行这些工作，也不把 W9 当作 W8 上线批准。

## 真实结果（2026-12-07/08）

- 三组真实请求完成：A 无 Skill、B 1.4.0、C 1.5.0
- 同一文学材料 SHA：`ca8744615a9c3cc77b52fa157a19ce0101156f4e67420d043457c83fa2689318`
- 实际总费用：**344,606 microCNY**（< ¥1.20）
- 逐次 Token/费用：

| 组 | Prompt | Completion | 实际 microCNY |
|---|---:|---:|---:|
| A 无 Skill | 794 | 1,237 | 94,438 |
| B Skill 1.4.0 | 2,864 | 1,190 | 118,152 |
| C Skill 1.5.0 | 2,492 | 1,465 | 132,016 |

匿名读本：[anonymous.md](../../research/dialogue_quality/w9/live-2026-12-07/anonymous.md)

私有组别映射保留在本机 `~/Documents/ChatGPT/w9-live-20261207-235932/private-mapping.json`，未提交。评分后再公开。

限制：每篇只有一次抽样；未记录逐次延迟；不宣称 1.5.0 普遍优于 1.4.0。未部署、未发送、未改生产默认 Skill。
