# W4-R2 素材完整性审计与补录

日期：2026-12-07。仅 QQ owner 与 iLink friend1 的 VERA（`shen_jianwei`）。未调用创作模型、未生成文章、未发送消息、未开启自动任务；1 元预算、Kimi 中国区 profile、DeepSeek + Pi 均未改变。

## R201 全源盘点（只读）

使用一致只读打开权威双库，读 schema 与实际行。正文一律不输出，仅计数。

| 来源 | QQ owner | iLink friend1 |
| --- | --- | --- |
| `conversation_events`（VERA） | 185 | 60 |
| `turns` 有正文（VERA，全部版本） | 17 轮 = 17 用户 + 17 助手消息 | 1 轮 = 1 + 1 |
| `turns` 旧版本 | 无（仅 v13） | 无（仅 v13） |
| `inbound_tasks`（VERA） | 278 completed + 2 failed；payload 非空 **0** | 39 completed + 1 failed；payload 非空 **0** |
| `outbound_parts` accepted | 698；body 非空 **0** | 90；body 非空 **0** |
| `task_commits` | 221（全部 committed） | 36（全部 committed） |
| `dw_material` | 36：17 用户 / 19 助手；history=1 共 32，实时 4 | 2：1+1，均 history=1 |
| 质量语料 `quality_turns`（VERA） | 193（v7:10、v8:31、v9:19、v10:19、v11:24、v12:8、v13:75） | 0 |
| 质量语料用途 | 用户 2026-12-07 02:05 明确授权用于文学创作；**已导入** | 用户 2026-12-07 02:12 授权为质量语料；**当前历史记录 0 条**，已开启未来质量采集 |

结论：`inbound_tasks.payload` 与 `outbound_parts.body` 已按既有归档策略清空，只剩元数据；旧版 VERA 正文不在 `turns`。合法可辨认的现存正文即上表 `turns`/已接受分片。QQ 质量语料在用户明确授权“用于文学创作”后导入；其中 v7–v12 保留真实版本，但当前缺少当时人物上下文，日期预检显示 `role_version_changed`，不篡改为 v13。friend1 无质量语料。W1-R1 的 22 条 friend1 历史事件为只剩元数据的事件，不是可用正文。

## R202 修复

- 导入器优先使用真实原始入站/已接受分片，`turns` 作为经过验证的回退；来源稳定键 `u:`/`v:`/`hist:`，不按正文全局去重。
- 已接受分片存在时不再导入整轮合并助手文本；已修正 1 条可证明的 round-level 重复（`hist:240:a`），保留 3 个 accepted part 作为 canonical。
- 移除 R1 的固定 v13 过滤：保留原始版本记录；当前仍以 v13 为可用版本，旧版本若无当时人物上下文则显示版本不兼容，不篡改版本。
- 留存改为订阅实际 `retention_hours`（当前 72h），按真实消息时间计算过期；未延长。
- dry-run 使用 SQLite `mode=ro`；apply 在事务内重核 user/VERA grant/channel/profile/consent/generation，变化即停。
- `dw_history` 授权范围按 scope/generation/consent/profile 合并为单行，重复 apply 不新增。
- 日期过滤修复：历史补录素材必须落在所选自然日窗口内（12-07 不再包含 12-06）。
- 修复新增 `history` 列后的实时采集 `INSERT ... SELECT` 列数，恢复采集。

## R203 实际补录与对账

- 本轮合法新增：**0**（无遗漏可补录）；重复删除：**1**。
- 重复 dry-run：importable 0、duplicates_removed 0、existing 38。
- `inbound/outbound` 现存正文 0，无法从已归档元数据恢复；未读取备份/WAL/日志。

| scope | 日期 | 用户 | 助手 | 合计 |
| --- | --- | --- | --- | --- |
| QQ owner | 2026-12-07 | 24 | 26 | **50** |
| QQ owner | 2026-12-06 | 162 | 162 | **324** |
| iLink friend1 | 2026-12-06 | 1 | 1 | **2** |

R1 基线 39（QQ37 + iLink2）→ 本轮 38（QQ36 + iLink2）：差值 -1 为上述已证明重复。friend1 只有 2 条是因为仅 1 轮 VERA v13 正文仍存在，其余 22 个历史事件已无正文。

管理端实际预检：

```text
QQ  dates: 2026-12-07 · 50 条；12-07 preview count=50 partial=true reason=null
    2026-12-06 · 324 条；preview count=324 partial=true reason=null（versions 7–13，历史版本兼容）
iLink dates: 2026-12-06 · 2 条；12-06 preview count=2 partial=true reason=null
    12-07 preview count=0 reason=material_unavailable
```

预检与 `prepare_day` 使用同一 `dw_material` 范围与版本过滤；历史素材始终 partial，不声称整日捕获。未创建任务、未调用 Kimi、未发送。

## 发布/回滚

- 生产 release：`~/Library/Application Support/BigFatFishBot-D16/releases/96a369d3`；源码 `96a369d3dd9a7e6d6e86de2abc34141ad8e0f76e`；manifest 520 项，SHA-256 `62fb11ce3745b926f42b79c70de3a22ceddab1605effa3d407c9abde41297020`。
- 维护工具 `scripts/w4_history_import.py` 位于 Git 工具树，不进入冻结 app。
- 回滚：删除 `dw_history` 范围与 `dw_material WHERE history=1`（先备份），实时素材/聊天/回执/文章保留；旧 D16/W4 release 可读 schema 11。
- QQ/iLink online、backlog 0；`active=pi/effective=pi`；`dw_jobs=0`、`dw_usage=0`；真实模型请求 0、发送 0；`auto_enabled=false`。

## 质量语料授权补充（2026-12-07 02:05）

用户明确授权将 QQ 质量语料用于文学创作后，导入 `quality_turns` 中 QQ owner 的 VERA 正文：

- 新增 338 条（169 轮 × 用户/助手）；其中 12-06 324 条、12-07 14 条。
- 重复跳过：17 轮已在 `turns` 中存在（34 条）。
- 总素材：QQ 374 条（12-06 324 / 12-07 50），iLink 2 条。
- 12-07 由 v13 素材组成，preview `count=50 reason=null`，可生成。
- 12-06 由 v7–v12 与 v13 混合，preview `count=324 reason=null`：使用当前最新 VERA 人物书创作，历史版本仅作为同一 VERA 的素材，保留原始版本/时间/来源，不修改历史记录、不恢复旧人物书、不注入当时未知隐藏剧情。
- 真实模型请求 0、文章发送 0；自动任务仍关闭。

## 剩余限制

- 12-06 日期已可用；历史素材仍标 partial，不声称整日完整捕获。
- 已归档的入站/出站正文无法恢复；不再扩大留存或恢复已删除内容。

## friend1 质量语料授权补充（2026-12-07 02:12）

- 已在 iLink 权威库为 friend1 写入 `quality_permission`（当前时间，不回溯）。
- friend1 历史 `quality_turns` 为 0，因此本轮导入新增 0；其仍存在的 1 轮 VERA 正文（2 条）已在写作素材中。
- 后续普通聊天会按质量语料策略进入 `quality_turns`（30 天质量留存）；维护导入器已允许在 `quality_writing=true` 时读取，届时可再次补录。
- 真实模型请求 0、文章发送 0；自动任务仍关闭。

## 历史版本兼容修复（2026-12-07 02:20）

- `planning.preflight`：仅拒绝版本号无效/高于当前人物书的素材（`role_version_unknown`）；低于当前版本的同一 VERA 素材允许使用，返回 `versions` 与 `historical_versions` 供管理端显示，日期保持 partial。
- `material.prepare_day`：不再因历史版本号不同拒绝；以当前最新 VERA 人物书生成，旧版本素材仅作为文本上下文，原 version/stamp/source 不变。
- 生产 release：`releases/7a03602d`；源码 `7a03602d21e6c9dec88a59da45a7eeda631b0028`；管理端预览：QQ 12-06 `count=324 reason=null versions=[7..13]`，12-07 `count=50 reason=null`；iLink 12-06 `count=2 reason=null`。
- 仍不生成文章、不发送、不开启自动任务；预算与聊天配置不变。

## 上下文预算修复（2026-12-07 02:30）

- 现象：生成按钮提示 `context_over_budget`。原因不是版本，而是 `MAX_INPUT=24,000` 装不下 324 条消息；两次“仅生成”留下 `skipped/context_over_budget` 任务，预检又把旧任务原因当作阻塞。
- 修复：日创作输入上限提高到 **64,000**（Kimi 1M 上下文，1 元预算仍可覆盖）；单篇报价按 48,000 输入估算；清理 2 条未调用模型、无 usage 的 skipped 任务（不删除任何正文/文章）。
- 结果：QQ 12-06 preview `count=324 reason=null`、12-07 `count=50 reason=null`；iLink 12-06 `count=2 reason=null`；报价 CNY 798,624 微单位（约 0.80 元）< 1 元。
- 生产 release `releases/c1e1346b`；源码 `c1e1346b9a6d219598eaa992f23132d6b90fdc63`；manifest 520 项，SHA-256 `ecfc76ad1999d73ff551555665df42ee0cae170d716f0fd021fe4aa06afa288e`。
- 未生成文章、未调用创作模型、未发送；`dw_jobs=0`、`dw_usage=0`、自动任务关闭。

## 上下文预算二次修复（2026-12-07 02:35）

- 64k 上限下实测 324 条 bound=**68,515**，仍超限；保守预算约 1.065 CNY，超过 1 元。
- 将提示内每条消息的时间由完整 ISO 时间戳压缩为 `HH:MM:SS`（日期由目标日确定；DB 仍保留完整原始时间/来源/版本）。
- 重新实测：bound=**63,007**，预计费用 **993,715 microCNY（0.994 元）**，低于 1 元且未放宽预算。
- 生产 release `releases/f4bc0c4d`；源码 `f4bc0c4d297563c9a8cc0449258f965e30558da4`；manifest 520 项，SHA-256 `a5c85dd22f70d041e2718780037be9717de89388393e5d8a780a313f920eb832`。
- 删除 1 条未调用模型的 `skipped/context_over_budget` 任务；QQ 12-06 preview `count=324 reason=null`、12-07 `count=50 reason=null`。12-07 已存在你手动生成的文章，未删除、未重生成。
- 本次未调用创作模型、未发送、未开启自动任务。

## 预算与上下文二次调整（2026-12-07 02:45）

用户要求同时提高金额与上下文预算：

- `MAX_INPUT`：64,000 → **128,000**；单篇报价按 96,000 输入估算（预览 CNY 1,422,624，约 1.42 元）。
- 写作预算：单篇/单用户/每日均 **5,000,000 人民币微单位（5 元）**，每日请求 3；`auto_enabled=false` 不变。
- 清除 12-06 的 `skipped/context_over_budget` 任务（未调用模型、无 usage）。
- 生产 release `releases/547e440a`；源码 `547e440aabe4de85bc1ba1e31ca4ff8e2fac5956`；manifest 520 项，SHA-256 `b7499a609f7559042c027ac7614087bcf2939dacf91e248d95b269fa42228891`。
- 管理端：QQ 12-06 `count=324 reason=null existing=null`；12-07 `count=50 reason=null`（已有你生成的文章，未重生成）；iLink 12-06 `count=2 reason=null`。
- 本次未调用创作模型、未发送、未开启自动任务。
