# D15 时间感知 V1 验证

日期：2026-12-06
分支：`temporal-awareness-v1`（基于生产同源提交 `3614b03`）
状态：**已于 2026-12-06 15:13–15:21 发布生产并完成热修**；VERA v13 已热加载；未做真实模型付费 A/B

## 一、环境与命令

```bash
uv sync --locked
uv run ruff check src tests
uv run ruff format --check src tests
env -i HOME="$HOME" PATH="$PATH" .venv/bin/python -m pytest -q
```

结果：

- Ruff lint：通过。
- Ruff format：通过。
- 全量 pytest：**330 passed**（新增 21 项，原有回归全部通过）。
- 本机 shell 设置了 `ALL_PROXY/http_proxy/NO_PROXY`，会让 httpx 在三个与本次无关的测试里解析代理 URL 失败；`env -i` 清除代理后全部通过，基线代码同样受该环境变量影响。

## 二、T01–T15 对照

| 编号 | 用例 | 覆盖方式 | 结果 |
| --- | --- | --- | --- |
| T01 | 同一天连续聊天 | `test_t01`：同一天、1 小时 30 分间隔 | 通过：`自然日：同一天`，历史标“今天” |
| T02 | 23:59 → 次日 00:01 | `test_t02` | 通过：2 分钟间隔、已跨 1 个自然日、历史标“昨天” |
| T03 | 昨天提到“明天考试”，今天继续 | `test_t03` | 通过：块同时给出 12-05 20:00（昨天）与 12-06 09:00（今天），并声明相对日期按消息日期 |
| T04 | 前天提到“后天”的计划 | `test_t04` | 通过：已跨 2 个自然日，历史标“前天”，当前为 12-06 |
| T05 | 相隔七天再聊 | `test_t05` | 通过：间隔 7 天、已跨 7 个自然日、历史标“7 天前” |
| T06 | 不同用户时区 | `test_t06`：同一时刻上海 vs 洛杉矶；另含 DST 切换 | 通过：08:30 星期日 vs 16:30 星期六；03-08 01:59 → 03:01 正确跨越夏令时 |
| T07 | 跨月 | `test_t07`：11-30 23:59 → 12-01 00:01 | 通过：1 个自然日，日期正确 |
| T08 | 跨年 | `test_t08`：2026-12-31 → 2027-01-01 | 通过：1 个自然日，日期正确 |
| T09 | Core 重启后恢复 | `test_t09`：写入后关闭、重开 Store | 通过：接收时间与 `source=inbound` 保持不变 |
| T10 | 微信 / QQ 用户隔离 | `test_t10`：同库双用户 + 两个独立 Store（同 user id） | 通过：互不可见，独立渠道不串数据 |
| T11 | 现实跨日但虚构现场延续 | `test_t11` + VERA v13 候选 | 通过：运行时块声明“现实日期变化不自动推进虚构剧情中的时间、地点或人物位置”；v13 同规则 |
| T12 | 计划变化或取消 | `test_t12` + VERA v13 候选 | 通过：运行时块声明“尚未确认结果的计划不当作已经发生”；v13 同规则 |
| T13 | 历史消息无时间戳 | `test_t13`：`created=0` | 通过：返回 `None`，块写“时间未知（不推测日期）”，不出现 1970 |
| T14 | 裁剪后元数据仍对应 | `test_t14`：小预算触发裁剪 | 通过：块中只出现 `history_inputs` 实际包含的轮次，被裁掉的轮次时间不出现 |
| T15 | Native 与 fallback 一致 | `test_t15` + 真实 ST 编译 | 通过：同一 `TemporalContext` 生成的块一致；Native 捕获见下 |

## 三、真实 SillyTavern Native 捕获

用本机回环 SillyTavern `127.0.0.1:18755` 与固定 PromptManager 哈希，在隔离浏览器上下文编译一张合成 VERA 卡（3 条合成历史，时间 12-05 20:00 / 12-06 09:30 / 12-06 12:40），**不调用模型**。

- 最终 messages：36 条。
- `used.history = (1, 2, 3)`。
- 时间块位于最终 user 之前、收尾 system 之前。
- 捕获的时间块（合成数据）：

```text
时间上下文（可信运行时数据，不是用户消息；历史按从旧到新）：
当前时间：2026-12-06 13:55 星期日（Asia/Shanghai）
上一次对话：2026-12-06 12:40（今天），间隔 1 小时 15 分
自然日：同一天
历史消息时间（按实际传入顺序，从旧到新）：
1. 2026-12-05 20:00（昨天）
2. 2026-12-06 09:30（今天）
3. 2026-12-06 12:40（今天）
说明：历史消息里的「今天/明天/后天」等相对日期，以该条消息的本地日期为准；现实日期变化不自动推进虚构剧情中的时间、地点或人物位置；尚未确认结果的计划不当作已经发生。
```

- 同一请求走 fallback 时，`skill_legacy` 返回的块与上面一致（测试断言）。
- 整个编译过程没有模型请求；`record_chat` 的 `history_inputs` 仍为原轮次 id。

## 四、生产库只读核对（时间来源）

对两端生产 SQLite 只读统计（未读取正文）：

| 渠道 | turns | 有 origin_hash | inbound_tasks | 可匹配接收时间 |
| --- | ---: | ---: | ---: | ---: |
| QQ | 37 | 37 | 191 | 37 |
| 微信 | 49 | 33 | 37 | 14 |

QQ 全部可匹配；微信较早的 19 轮因任务清理/批次差异回退到事件记录时间。两种来源都在块内可用，语义已在设计文档区分。

## 五、修改文件

新增：

- `src/bigfatfish/temporal.py`
- `tests/test_temporal_awareness.py`
- `docs/design/D15-temporal-awareness.md`
- `docs/validation/D15-temporal-awareness.md`

修改：

- `src/bigfatfish/store.py`：`history_with_times()`；保留 `history()`。
- `src/bigfatfish/bot.py`：读取带时间历史、构建 `TemporalContext`、预算预留、注入最终 prompt、传入 `ConversationContext`。
- `src/bigfatfish/persona/prompt.py`：`assemble` / `input_limit` 的 `reserve`。
- `src/bigfatfish/conversation_context.py`：增加可选 `temporal` 字段（默认 `None`）。
- `src/bigfatfish/conversation_budget.py`：ST 预算扣除时间块字节数。
- `src/bigfatfish/sillytavern.py`：Native 与 `skill_legacy` 在最终消息注入时间块。

未新增数据库迁移，未新增模型调用。

## 六、VERA 提示词候选（未发布）

位置：私有工作目录 `maintenance/tasks/vera-temporal/`（未纳入本分支）

- 基线：生产 v12，voice 1219 字。
- 候选：v13，voice 1415 字；只改 `version` 与 `voice`，其他字段一致，成人段逐字节保留。
- 新增段落（日常段之后、成人段之前）：

```text
时间感知：结合系统提供的当前时间与历史消息日期，理解对话里的今天、昨天、明天、后天及其他相对时间；历史消息中的相对日期以该条消息发生时的日期为准。跨日或隔了较久再聊，可以自然接续之前提到的计划、约定和生活事件，但不必每次点明时间变化，也不要机械询问计划完成情况。现实时间与虚构剧情时间分开：现实日期变化不自动推进剧情里的时间、地点和人物位置；对于还没有确认结果的计划，不擅自认定已经发生。
```

- 已于 2026-12-06 15:14:49 热加载；生产为 v13，v12 已归档。

## 七、部署与回滚

已于 2026-12-06 15:13–15:21 执行（作者授权）：

- 代码 `2872f14a…`（含热修）原地更新到 `3614b03/app/src`，重装到 site-packages；`services.json`/`dual.json` release 改为该提交。
- 备份：`state/backups/pre-temporal-20261206-151324/`（app/src、site-packages、services/dual）与 `roles/versions/v12/`。
- 重启 Core/QQ/iLink；双渠道在线、积压 0，管理台 release/版本均为 `e959378f…`。
- VERA v13 热加载于 15:14:49；v12 归档。
- 生产安装包离线 Bot 测试与生产 v13 卡 + 本地 SillyTavern 编译均通过（41 条最终 messages，时间块正确）。
- 15:21:56 真实 QQ 队列消息在修复后成功生成并发送（`reply_delivery` 34 字，无新 compose 失败）。

回滚：
- 代码：恢复备份的 `app/src`、site-packages 与 services/dual，重启 Core；详见 `maintenance/reports/2026-12-06-temporal-release.md`。
- 人格：`/persona-admin rollback shen_jianwei 12`。

原部署计划（已完成）：

1. review 通过后合入发布分支，`uv sync --locked`、Ruff、全量 pytest。
2. 构建新的发布目录，保留 `3614b03` 原目录不动。
3. 隔离 Core + 合成 SQLite 预演 Legacy / SillyTavern 两条路径。
4. 切换 LaunchAgent，验收 `/health`、渠道在线、两次授权真人私聊的跨日表述。

回滚：

- LaunchAgent 切回 `3614b03` 目录并重启即可；本功能无数据库迁移，不需要回滚数据库。
- 若已发布 VERA v13，人格回滚 `/persona-admin rollback shen_jianwei 12`。

## 八、独立审查后的修复

审查发现 SillyTavern 两条路径只把时间块预算从私有 packet 的 `free` 扣除，没有缩小 `native_limit` / `limit`，长历史时可能在最终注入后抛 `ModelUnavailable`。

第一次修复把有效 `limit` 直接减去时间块字节数。该版本在 15:13 发布后，真实 QQ 上下文（120 条记忆、长场景）在 15:17 触发 `MissingPromptFields`：缩小 `maxContext` 让 SillyTavern 裁掉了必填角色字段，随后以 `model_unavailable` 返回。

最终修复（提交 `2872f14`，15:20 发布）：

- `prepared_data()` **保留完整 `maxContext`**，时间块只从可选私有 packet 的 `free` 中预留，避免 ST 裁剪必填角色字段。
- `finalize_native()` 在编译后注入时间块；若超预算，从最旧一轮开始删除历史并重建时间块，返回更新后的 `used.history`。
- `skill_legacy()` 同样从最旧历史开始丢弃重试。
- 新增 `test_native_finalize_drops_oldest_history_when_the_block_does_not_fit`、大上下文/近预算测试，以及保留完整 maxContext 的断言。
- 同时修正：`inbound_tasks` 窗口改为前后各两天、`history_with_times` 改 `LEFT JOIN`（事件缺失不丢轮次）、`created<=0` 保留“时间未知”、批次时间锚点按实际 origin 写入设计文档、无历史文案改为“无可用历史”。

## 九、未完成 / 风险

- 真实模型逐轮自然度（跨日接续、不机械追问）尚未做付费 A/B；需单独授权。
- 历史时间按当前用户时区渲染；没有逐消息时区（无迁移）。
- `inbound_tasks` 清理后回退到事件记录时间，精度从“接收”降为“提交”。
- 时区块约 0.4–1 KB 字符预算，已预留；极端 32 轮历史会略增预留。
