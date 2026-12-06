# D15 时间感知 V1（设计）

日期：2026-12-06
状态：2026-12-06 15:20 已发布生产（含 ST 预算热修）；VERA v13 已热加载

## 目标

让普通模型调用拿到程序生成的可信时间上下文：当前日期/时间/星期、用户时区、上一次有效对话时间与间隔、跨自然日数量，以及**实际传入模型**的历史轮次时间。历史里的「今天/明天/后天」以该条消息发生时的日期理解；现实跨日不自动推进虚构剧情。

## 非目标

- 不新增数据库字段或迁移。
- 不新增任何模型调用。
- 不改变记忆检索、压缩、剧情证据、质量反馈的数据结构。
- 不把时间写进用户原始消息或历史正文。
- 不在本轮发布 VERA v13（需作者授权）。

## 时间来源与语义

| 来源 | 取值 | 语义 | 使用条件 |
| --- | --- | --- | --- |
| 渠道接收时间 | `inbound_tasks.created` | 平台消息被 Core 接收的时间 | 能通过 `fingerprint(message_key) == conversation_events.origin_hash` 匹配到对应任务 |
| 事件记录时间 | `conversation_events.created` | 回合提交、写入 `turns` 的时间（通常在一次生成之后） | 无匹配任务、任务已清理或非统一渠道 |
| 无 | `None` | 不可信 | `created <= 0`（例如旧库迁移写入 0） |

匹配在 `Store.history_with_times()` 内完成：先取最近 `limit` 个 `turns` 及其 `event_id`，再在事件时间前后两天窗口内查询该用户的 `inbound_tasks`，用 Python 的 `fingerprint(message_key)` 与 `origin_hash` 对齐。批次合并消息使用批次实际 origin 对应任务的接收时间；`bot.py` 取批次最后一条，受 `merge_seconds` 限制（默认 0.65 秒，最大 3 秒），仍是可信的“本批到达时间”。

不修改 `Store.history()` 的三元组接口；新方法只供时间上下文使用。

## 用户时区

复用 `tool_preferences.timezone`（`/timezone` 命令维护），默认 `Asia/Shanghai`。使用 `zoneinfo.ZoneInfo` 和带时区的 `datetime`，不读取服务器本地时区。用户配置无效或 tzdata 缺失时回退到 `Asia/Shanghai`（再退到固定 UTC+8），不阻断对话。

历史时间按**当前**用户时区渲染。当前没有逐消息时区字段；用户跨时区修改设置后，旧消息在午夜附近可能显示为另一天。因此说明文案写“按当前时区设置换算”，这是已知限制，不在本版新增迁移。

## 数据结构

```python
TurnTime(turn_id, epoch, source)  # source = inbound | event | 无
TemporalContext(now, zone, zone_name, turns, last_at, last_source, gap, day_delta)
```

`TemporalContext.block(turn_ids)` 生成一段纯文本，包含：

- 当前时间、星期、IANA 时区；
- 上一次对话的本地时间、相对日（今天/昨天/前天/N 天前）、间隔；
- 同一天/已跨 N 个自然日；
- 按实际传入顺序列出的历史时间（序号、日期时间、相对日）；无时间时写“时间未知（不推测日期）”；
- 相对日期解释、虚构时间不自动推进、未确认计划不当已发生。

块是运行时数据，不是用户消息。

## 注入路径

| 路径 | 预算预留 | 时间块对齐 | 位置 |
| --- | --- | --- | --- |
| Legacy（`PromptBuilder.assemble`） | `reserve=temporal.reserve_chars()` | `assembled.history_inputs`（裁剪后的真实轮次） | 加在最终 user 之前；若前面是收尾 system（Reminder），放在该 system 之前 |
| SillyTavern Native | `prepared_data` 扣 `reserve_bytes()` | `used_history(context, messages, structured)`（编译后真实保留的轮次） | 编译完成后、最终 system/user 之前 |
| SillyTavern fallback（`skill_legacy`） | 同上 | 逐轮试算得到并返回的 `used_ids` | 最终 user 之前 |

- 预算预留取本次**实际可能传入窗口**的块长度上界（Legacy 用 `history[-keep:]`，ST 用 `context.history`，字符/字节分别计算），因此在裁剪后不会溢出。
- ST 的 `prepared_data()` 直接把有效 `limit` 减去时间块字节数；Native 的 `native_limit`、fallback 的历史试算和最终 `within_limit` 都使用这个有效上限，而不是只在私有 packet 上扣减。
- `history_inputs` 仍按原逻辑记录，时间块不进入历史、记忆、质量或剧情。
- ST Native 的 `system` 必填字段检查在注入前完成；编译后由 `finalize_native()` 注入并重新做 `within_limit` 检查。
- 无 `context.temporal` 的旧调用保持原行为（默认 `None`，预留 0）。

## 为什么能保证“最终消息”正确

- Legacy 的最终消息由 `make_prompt()` 返回，测试直接断言该列表。
- ST Native 的最终消息由 `prepare()` 返回；2026-12-06 已用本机 SillyTavern 真实编译三条合成历史，捕获 36 条消息，确认时间块在最终消息内、`used.history=(1,2,3)`。
- ST fallback 的最终消息由 `skill_legacy()` 返回，测试断言块与 `PromptUse.history` 对齐。
- 三条路径共用 `TemporalContext.block()` 与 `inject_time_context()`，避免文本漂移。

## 隐私与隔离

- `history_with_times()` 按 `user_id + persona_id` 查询；时间块只来自当前用户当前人格的 `turns`。
- 微信与 QQ 的 Store 独立，跨渠道不会共享；同一渠道不同用户也不会。
- 块内只有日期时间和固定的解释文字，不含消息正文、昵称、平台 ID 或凭证。
- 不新增日志内容；`persona_context` 仍只记录模块估算。

## 已知限制

1. 历史时间用当前时区渲染；没有逐消息时区。
2. `inbound_tasks` 会按 journal 保留策略清理，清理后回退到事件记录时间（仍可用，语义不同）。
3. 旧库迁移事件的 `created=0`，显示“时间未知”，不伪造日期。
4. 批量消息使用首条到达时间。
5. 时间块占用约 0.4–1 KB 字符预算；已从人格上下文中预留。
6. “上一次对话”是会话记录层信息；若本轮裁剪没有包含最新轮次，仍会显示上次时间，但历史列表只列实际传入轮次。
7. Linux 部署镜像若缺少系统 tzdata，非默认时区会回退到 UTC+8；macOS 生产不受影响。
8. `input_limit` 对 SillyTavern 路径也扣除了时间块预留；通常 `max_input_chars` 更小，影响可忽略，但极端大角色的输入上限会比 ST 实际可组装能力更保守。
6. 真实模型对“跨日接续计划”的自然度仍需作者授权的合成 A/B 或真机观察。

## 部署方案（2026-12-06 已执行）

1. 在 `temporal-awareness-v1` 分支完成 review、ruff、全量 pytest。
2. 经作者批准后，把提交合入发布分支，用锁定的 `uv sync --locked` 构建新的发布目录（或按现有 D14 发布流程复制 `app`）。
3. 先在一套隔离 Core + 合成 SQLite 验证：Legacy 与 SillyTavern 两条路径的时间块、预算、历史对齐；不接真实好友。
4. 切换 LaunchAgent 到新发布目录，保持旧 `3614b03` 目录不动。
5. 验收：`/health`、管理台渠道在线、`core.log` 无新增错误、两次真实私聊（作者授权）确认跨日表述。
6. 回滚：LaunchAgent 切回 `3614b03` 目录并重启；数据库无需回滚（本功能无迁移）。

## VERA 提示词

v13 候选在 `maintenance/tasks/vera-temporal/`：在 v12 voice 的日常段之后、成人段之前加入一段“时间感知”，保持现有结构；voice 1219 → 1415 字，成人段逐字节保留。**未发布**，需单独授权。
