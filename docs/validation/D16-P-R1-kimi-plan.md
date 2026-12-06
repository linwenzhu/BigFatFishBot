# D16-P-R1 Kimi 真实验收计划与实际结果

## 当前实际配置（只读核对）

- active profile：`kimi`
- provider：`kimi`
- model_id：`kimi-k3.1-pro`
- 工具能力：`function_calling=true`、`json_mode=true`
- 费率：输入 2,000,000 microUSD/百万 Token，输出 10,000,000 microUSD/百万 Token
- 生产选择文件未被修改；Mistral 已有结果保留。
- 当前生产 `AGENT_WEB_ENABLED=true`、搜索 Provider `deepseek_rest`、搜索日费用上限 100000 micro；这不是 Kimi 搜索能力的证明。

## 预算/请求状态

原批准：1,000,000 microUSD、20 次请求；历史实际：18 次、12,265 microUSD。剩余可用：**987,735 microUSD、2 次请求**。

因此任何 Kimi 真实矩阵（A 普通、B calculator、C 顺序双工具等）都需要**新增请求次数授权**；不能自动扩大原授权，也不能用剩余金额替代请求次数。

## 待批准矩阵（最多 4 次请求/场景）

| 场景 | 最坏请求 | 最坏输入/输出 | 估算上限 |
|---|---:|---:|---:|
| A 普通闲聊，不启动 Pi | 1 | 80,000 / 1,600 | 176,000 micro |
| B 单 calculator | 4 | 80,000 / 1,600 每次 | 704,000 micro |
| C calculator→datetime 顺序 | 4 | 80,000 / 1,600 每次 | 704,000 micro |
| D 搜索证据 | 4 + 搜索费 | 以实际搜索 Provider 价格为准 | 需单独批准 |
| E 工具错误/预算 | 0 外部（fake） | — | 0 |
| F 真实 SillyTavern Native | 最终回复 1–2 | 80,000 / 1,600 | 需单独批准 |

上表是最坏估算，不是供应商账单。若实际价格、模型 ID、工具能力或代理不可用，停止并报告，不换 Provider。

## 离线协议验证

- `tests/test_kimi_model.py`：现有 Kimi 请求/工具/推理字段协议测试。
- S215 `test_pi_sillytavern_evidence.py`：Pi 工具证据进入 ST 的离线路径。
- 未执行真实 Kimi 请求。

## 状态

**A/B/C 已执行；D/E/F 未执行。** 用户已批准新 Kimi 账本 20 请求 / 987,735 microUSD。

## 实际执行结果（用户批准 20 次请求；费用上限 987,735 microUSD）

- active profile：`kimi`；model `kimi-k3.1-pro`；provider `kimi`；function_calling=true。
- 新 approval `kimi-r1`：20 次请求、987,735 microUSD 硬上限；隔离内存 Store、合成用户/角色。
- 实际 Kimi A/B/C：
  - A 普通闲聊：1 请求，487/68 Token，1,654 micro；Pi 未运行。
  - B calculator：3 请求，1,699/411 Token，6,588 micro；`calculator` 成功。
  - C calculator→datetime：3 请求，2,132/718 Token，10,064 micro；两工具成功，顺序规划。
- 之前 B 因 `turn_cost_limit` 失败 1 请求/3,298 micro；已保留在 Kimi 账本，不删除。
- Kimi 账本合计：**10 请求、26,386 microUSD**；remaining 10 请求 / 961,349 microUSD。
- 原始 18 次/12,265 micro 与 Kimi 账本分开保留；总计 28 次、38,651 microUSD，仍低于 1,000,000 microUSD 总费用上限。
- D/E/F 真实场景仍未执行；真实搜索/SillyTavern Native 未执行。
