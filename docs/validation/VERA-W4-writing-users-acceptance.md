# W4 创作用户开通验收

日期：2026-12-07。用户授权将本人 QQ 账号与 iLink `friend1` 设为创作、素材采集、手动推送用户；每日自动推送保持关闭；预算保持 1 元人民币；Kimi 中国区配置不变。未生成文章、未发送消息。

## 授权核对

- `users.consent=1`：QQ owner `c9a324…`、iLink friend1 `03fac0…` 均已同意；`persona_grants` 含 `shen_jianwei`；`model_consent` 记录保留。
- QQ owner 原 `users.state=pending`（管理员配置但未置 allowed），按本次授权更新为 `allowed`；未新增或重复任何确认码。
- 未读取或输出原始账号/消息内容；仅用本机 OneBot `get_friend_list` 只读匹配现有指纹，未发送 QQ 消息。

## 实际配置

- `dw_config`：`enabled=true`、`capture_enabled=true`、`channels=["qq","ilink"]`、`auto_enabled=false`、`delivery=false`、`currency=CNY`、`profile=kimi-cn`、`per_article=per_user=daily_budget=1,000,000`（1 元）、`daily_requests=2`。
- 订阅（两库各一条）：
  - QQ owner：`channel=qq`、`model_policy=4`、`model_since/manual_since/review_since` 已设置、`delivery=0`、`auto_due=NULL`、`eligible=true`。
  - iLink friend1：同上，`channel=ilink`。
- 管理端 `/v2/admin/daily-writing`：`approved=true`、`enabled=true`、`capture=true`、`auto=false`、`delivery=false`、`total=2`，两条均 `eligible=true`、`manual_since/review_since` 非空、`auto_due=null`。
- 预算与模型不变：CNY 1 元，Kimi 中国区 `kimi-k3.1-pro`，费率 13/68/1.3/13 每百万 Token，FX 0.16 USD/CNY。

## 未执行

- 未生成文章、未发送任何消息、未激活自动推送；`dw_jobs=0`、`dw_usage=0`、真实模型外部调用 0。
- 指定日期生成与推送入口可用；实际生成需所选日期存在授权素材（采集自本次开启后开始积累）。

## 服务状态

QQ online/accounts=1、iLink online/accounts=3、backlog=0；`active=pi/effective=pi/fallback=false`；W4 Core/adapters 唯一消费者。
