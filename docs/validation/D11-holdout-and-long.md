# D11 独立留出与长对话验收

## 当前结果

已冻结用例、执行入口与请求预算。独立留出和长对话暂无真实模型评价结果。真人失败材料只接收作者主动提供并明确授权的脱敏片段。

| 矩阵 | 每个引擎的轮次 | SillyTavern 对 Legacy 峰值 | MaiBot 对 Legacy 峰值 |
| --- | ---: | ---: | ---: |
| 独立留出 | 12 | 36 请求 / $0.175680 | 84 请求 / $0.465120 |
| 固定长对话 | 2 组 × 8 | 48 请求 / $0.234240 | 112 请求 / $0.620160 |
| 滚动长对话筛查 | 2 组 × 8 | 48 请求 / $0.234240 | 112 请求 / $0.620160 |
| 滚动长对话正式对照 | 12 组 × 8 | 288 请求 / $1.405440 | 672 请求 / $3.720960 |

表中是按每个入口的最大输入、最大输出、允许请求及保守无缓存单价预留的上限，包含两组引擎。实际调用更少时按供应商返回用量结算，缺失用量保留预留。作者可以批准低于峰值的金额，耗尽时剩余位置保留为未执行或失败。第二轮用量存档，无法作为新一轮额度。试运行 QQ 配额不参与实验。

## 阶段与指标

1. 优先运行 Legacy 与 SillyTavern 的 12 个留出场景，同模型和冻结上下文。页面每题只比较两条回复，报告按角色的胜负平、严重失误及评分覆盖。作为正式选型证据时，需另有逐条六维评分与明确的严重失误判断。
2. 通过后对两个代表性场景分别做固定历史和自然演进测试。固定历史验证相同输入下的长上下文一致性，滚动运行只带上同一引擎实际交付的历史，MaiBot 部分交付仅纳入已确认的连续前缀。
3. 再决定是否执行 12 组正式滚动实验。保留失败、重试、原生分段和实际交付，汇总多轮人格漂移、修复、估算用量以及模型请求与本机交付两种延迟。新增模型或表达消融单独拟定预算。
4. 最终按 D11 门槛决定引擎。任何候选的部分样本改善都需要独立复现，并同时检查 TAFFY 和 VERA。

冻结配置可先打印，无需付费或实验密钥。

```sh
uv run --locked python -m research.dialogue_quality.study_budget plan --kind holdout --candidate sillytavern
uv run --locked python -m research.dialogue_quality.study_budget plan --kind long-fixed --candidate sillytavern
uv run --locked python -m research.dialogue_quality.study_budget plan --kind long-screen --candidate sillytavern
```

独立批准后，用 `study_budget authorize` 写入绑定的现金上限和作者批准凭据，再以 `experiment --approved-live --study-id` 启动付费出口。实验 ID 对应固定候选、固定语料指纹和私有 SQLite 钱包。固定和滚动调用使用不同路由作用域。端口、进程重启、换输出位置都不能再开同一实验钱包。以原生适配器的 `--set holdout` 执行留出，或用 `--long GROUP` 加可选 `--rolling` 执行单个长会话。留出结果可用 `blind_review --holdout-candidate sillytavern` 生成双选 HTML。
