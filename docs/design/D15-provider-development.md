# D15 Provider 开发和运维指南

## 新建适配器

1. 在 `src/bigfatfish/providers/<adapter>.py` 实现 `ProviderModel`。从 `Connection` 和 `Profile` 读取端点及模型，向 `Connection.key()` 读取密钥。实现统一 `complete`、`catalog`、`output_bound` 和 `quality_options`，统一输出费用、用量和安全错误。
2. 在 `src/bigfatfish/model_provider.py` 的 `default_registry()` 注册适配器名和构造函数。核心模块和 Vue 页面通过协议和模型目录读取元数据。
3. 添加私有配置项及离线测试。需要默认模型时同步维护配置示例和官方能力引用。测试使用 HTTP Mock 或无网络 Fake，覆盖成功、身份不符、异常、令牌和权限。
4. 已有兼容适配器可以直接复用的服务仅需新增私有配置及适用的 Mock。调用前审核目标端点、数据处理条款、账户 ID 和价格表。

## 配置兼容服务

复制 [示例](../../deploy/d15-model-profiles.example.json) 到本机 0600 文件，在 `providers` 加入实例。以下片段使用文档示例域名。填写管理员实际核实过的端点和账户密钥引用。

```json
{
  "service-instance": {
    "adapter_type": "openai-compatible",
    "display_name": "已审核的服务名",
    "base_url": "https://provider.example/v1",
    "api_key_file": "/absolute/private/provider.key",
    "timeout": 90
  }
}
```

为 `profiles` 下的实例添加一个条目。列出真实的 `model_id`，以及账户验证的额外 `response_model_ids`。选择 `token_field` 为 `max_tokens` 或 `max_completion_tokens`。在 `capabilities` 里明确填写支持情况和已核实的上下文/输出上限。确认为支持时再填 `reasoning_effort` 和可选的 `reasoning_reserve`。在 `rates` 逐项填写 `input`、`output`、`cached`、`write`，整数单位为每百万 Token 的 USD 微美元，即 1 美元等于 1000000 微美元。输入输出须为正，已确认无需独立缓存费时填写适用费率。若无分项且缓存写仍按输入收费，`write` 填输入价。通用适配器的模型选择名可与其他服务重复，`profile_id` 唯一。

连通性及费用验收依次查阅精确账户、地域、版本的官方模型卡和价目表，核对管理台目录与别名，使用合成历史在批准额度内执行真实探测，再检查 JSON object、JSON Schema 和工具回传。对账前核对输入、输出、缓存及推理的用量字段。真实请求的预算由作者批准后才可执行。现有探测入口接受全局活跃选择，输出配置及返回 ID 和费用估算。

```sh
uv run --locked bigfatfish model-probe \
  --env-file /absolute/private/connection.env \
  --max-cost-micros APPROVED_MICRODOLLARS
```

## 旧配置、发布与回退

- 沿用旧 `MODEL_PROVIDER=deepseek` 或 `kimi`、对应的 `DEEPSEEK_*` / `KIMI_*` 及旧选择文件。已有 Kimi 用户授权有效。旧 DeepSeek 若接的是其他服务地址，首次在 D15 使用须按该端点重新授权。REST Search 的现有 `AGENT_*` 设置保持原机制。
- 部署前先把 D15 本地提交移植到核实后获准的 DSH 生产程序基线，保留较新的角色卡、时间状态和运维修复。使用独立环境与合成输入复跑全量、原生 Prompt Manager 及两渠道用例。审核部署目录、费率、凭证引用和数据处理条款。保存程序、活跃选择文件和隔离数据库的备份。
- 首次启动继续用现有活跃配置。验证 Core、目录、预算和两渠道。切换前排空两端队列，使用模型页面完成目录验证及确认，观察实际响应模型、预算和受理回执。手机实际收到需要单独验收。独立授权按两端各自用户记录管理。
- 模型回退使用管理台的前一配置或显式选择此前配置。确认当前配置和目标，待队列为空后重新核对模型与用量。服务程序回退使用备份的旧程序和旧格式选择文件。D15 的附加计量表可随原数据库保留，旧程序继续累积共有的日额度。备份数据库还原只用于获批的数据库修复，避免回滚后抹掉最新额度和用户数据。
