# D16 S238 双渠道 SQLite 迁移与无损回滚演练

日期：2026-12-06（北京时间）。执行范围：仅 S238/S234 数据迁移与回滚硬关卡。**未停机、未修改生产、未启动生产适配器、未调用真实付费模型、未上传数据库/聊天/密钥、未提交 Git。**

候选：`194145b30fe3b6f210a786bf8ecc01ae8074d866`，分支 `dsh/d16-pi-runtime`，工作树根 `codex-d15-provider-deploy`。
机器可读证据：[D16-S238-migration-rollback-drill.json](D16-S238-migration-rollback-drill.json)。
可重复执行器：[scripts/s238_migration_rollback_drill.py](../../scripts/s238_migration_rollback_drill.py)。

## 结论

**PASS。** 234 项断言全部通过，顶层命令退出码 `0`：

```text
S238 PASS: {'baseline_total': 8055, 'final_total': 8070, 'new_total': 15} qq,
           {'baseline_total': 2386, 'final_total': 2404, 'new_total': 18} ilink
```

旧程序（实际生产 D14 app）在候选迁移并写入新消息、outbox、receipt、去重记录后，能重新打开同一受控状态：旧行和新行均可读取，`integrity_check=ok`，外键违规 0，重放同一 `message_id` 不产生重复行，冲突内容返回 409。候选与旧程序的 SQLite schema 完全一致，因此**不涉及反向迁移**；回退**没有**用旧备份覆盖新行。

## 只读生产盘点

| 项 | 证据 |
|---|---|
| 实际 Core 进程 | PID `64201`，`~/Library/Application Support/BigFatFishBot-D14/3614b03/app/.venv/bin/python -m bigfatfish.unified.cli core --env-file .../state/core.env --host 127.0.0.1 --port 8810 --dual-config .../state/dual.json --admin-dist .../app/web/dist` |
| 实际 Core 代码 | D14 app 目录（非 Git checkout，无 commit 元数据）；`database.py`/`unified/journal.py`/`unified/migration.py` 与候选逐字节一致（sha256 见下） |
| Core 依赖 | Python 3.12.14；aiosqlite 0.22.1、fastapi 0.165.0、uvicorn 0.55.0、httpx 0.29.0、pydantic 2.14.4、openai 2.54.0（旧/候选相同） |
| launchd | `com.bigfatfishbot.v2.candidate.core`、`.qq`、`.ilink`；core plist 通过 `scripts/unified-ops.py --config state/services.json run core` 启动 |
| 适配器 release | `b49b0ad5efe34ea170f7bf090fe034df89e6beef`。**这是适配器标识，不是 Core 版本**，未用于推断 Core 代码 |
| 生产数据库根 | `dual.json` 指向 D11：QQ `~/Library/Application Support/BigFatFishBot-D11/f7b6e9e/qq/core`，iLink `~/Library/Application Support/BigFatFishBot-D11/f7b6e9e/wechat` |
| 生产 WAL | QQ `bot.sqlite3-wal` 4,445,512 B、iLink 4,206,552 B；`-shm` 各 32,768 B；DB 文件权限 `-rw-------` |
| 生产 DB mtime | 演练前/后只读检查均为 QQ `2026-12-06T17:58:06`、iLink `2026-12-06T00:36:16`；未因本轮变化 |

实际 Core app 不是任何一个已归档 commit 的精确快照（与最近归档 commit 仍有若干文件差异，且缺少 Pi runtime 文件），因此不能把适配器 release 当作 Core commit。本演练以**实际运行的 D14 app 解释器/包**作为旧程序身份，并单独核对数据库相关模块哈希：

```text
database.py   d8bd6f1203fd2a2fcaca0ace4803e3e82dfdbb5549dce65b69bc5412ac100864  old == candidate
journal.py    9d5a86df0f842afe0fc7cc179d1997e0310a5434cff86820e28e3ec23f7eb0f1  old == candidate
migration.py  21045df1c4bfbf26efd135f227a923f36561e34a5f49e7c712b0d34f1aba3468  old == candidate
```

## 受控备份与 0600 权限

只读使用已存在的 2026-12-06 备份，未重新打开生产库：

| 渠道 | 字节 | sha256 | 权限 | inventory 核对 |
|---|---:|---|---|---|
| QQ | 2,121,728 | `4e6f94dea3d9ca9dd5e7ad6b06405f1ea2eb826bbdaf63ca6007580e6c2f2248` | `-rw-------` | 匹配 |
| iLink | 897,024 | `b4418e6ad2ab2b3ef9673a884706853299c55fb2a7341866b6037ab5c6cd15bb` | `-rw-------` | 匹配 |

每库先做只读 baseline：`integrity_check=ok`、`foreign_key_check` 空、`user_version=11`；QQ 50 表、iLink 49 表。备份无 WAL 旁文件。演练副本由 `copyfile` 生成、`chmod 0600`、目录 `0700`，路径在 `data/s238-drill/<UTC>/`（Git ignored），演练后默认删除；**未保留数据库副本**。

## 实际执行序列与结果

### 1. 旧程序读取副本并关闭

旧 D14 venv 执行同一 `inspect` 子命令，`Store.open` 实际跑旧版迁移逻辑：

- QQ/iLink：`user_version=11`，`integrity_check=ok`，外键违规 0。
- QQ 50 表、iLink 49 表；全表行数与 baseline 完全一致（旧程序打开没有新增/删除任何行）。
- 旧程序同样解析生产 persona 与模型配置（见“配置/人格”）。

### 2. 候选程序打开同一状态

候选 venv 执行 `inspect`：

- `user_version=11`；SQLite schema 对象摘要与旧程序打开后的摘要完全一致：
  - QQ `1271320717a3…`，iLink `b357e739cb95…`（完整摘要见 JSON）。
- 全表行数与旧程序读取后一致；候选 open/migrate 没有改动旧数据。
- 候选与旧程序 persona 注册表完全一致。

### 3. 隔离候选 HTTP（DemoModel/Fake Provider，无真实适配器）

候选 `core --demo` 使用独立回环端口、独立 `dual.json`、独立合成 token、`AGENT_TOOLS_ENABLED=false`，只读写演练副本；两个 Core 子进程的 `cwd` 也设为演练目录，不使用生产 app/state 作为工作目录。未启动 QQ/iLink 消费者。每渠道执行：

1. 普通合成消息 → 隐私提示；claim + `receipt accepted`。
2. `/consent` → 合成管理员同意；claim + `receipt accepted`。
3. 普通合成聊天 → DemoModel 回复；claim + `receipt accepted`。
4. 重放完全相同的 `message_id`/正文 → HTTP 202，返回同一 task id。
5. 同一 `message_id` 改正文 → HTTP 409。

结果：每渠道 3 条合成 inbound、3 个 outbound part 全部 accepted、1 个 chat turn；注册 1 个合成用户。DemoModel 无外部请求、无密钥、无费用。QQ 与 iLink 使用不同合成 account/sender/token，数据与身份隔离。

### 4. 候选关闭

`SIGTERM` 后 uvicorn 完成 `Application shutdown complete` 并回收 stores；进程退出码 `-15` 是 uvicorn 在优雅关闭后重新抛出捕获信号，属预期，不是强杀。关闭时 WAL 保留已提交帧：QQ 527,392 B、iLink 444,992 B（另有 32,768 B `-shm`），由下一步旧程序实际恢复。

### 5. 旧程序回滚读取候选状态

旧 D14 Core 用同一 `dual.json` 启动（独立端口、Demo），首先自然恢复候选留下的 WAL；随后：

| 渠道 | 旧行读取 | 候选新 notice | 候选新 consent | 候选新 chat | 重放 | 冲突 |
|---|---|---|---|---|---|---|
| QQ | 200 completed | 200 completed | 200 completed | 200 completed | 202 同一 task | 409 |
| iLink | 200 completed | 200 completed | 200 completed | 200 completed | 202 同一 task | 409 |

旧程序重放/冲突后行数不变；随后旧 `inspect` 再读：`user_version=11`、`integrity_check=ok`、外键违规 0、schema 摘要与候选一致、无 WAL 旁文件。**没有用旧备份覆盖新行**（`backup_restore_used_for_rollback=false`）。

## 行数与内容保留

关键表 baseline → final（其余表见 JSON）：

| 表 | QQ | iLink |
|---|---:|---:|
| users | 2 → 3 | 3 → 4 |
| inbound_tasks | 274 → 277 | 37 → 40 |
| outbound_parts | 661 → 664 | 87 → 90 |
| task_commits | 207 → 208 | 36 → 37 |
| turns | 51 → 52 | 49 → 50 |
| conversation_events | 207 → 208 | 149 → 150 |
| seen（iLink finish 写入） | 12 → 12 | 212 → 215 |
| `d13_qq_routes`（完成后清理） | 0 → 0 | 不存在 |

所有 baseline 表行数在 final **只增不减**。内容级保留（不读取正文，只聚合长度和主键范围）：

- QQ `turns`：51 行/3,634 字符 → 52 行/3,737 字符，`id` 1..207 → 1..208。
- QQ `memory_items`：149 行/1,912 字符不变，`rowid` 1..149。
- iLink `turns`：49 行/3,671 字符 → 50 行/3,774 字符，`id` 1..145 → 1..146。
- iLink `memory_items`：96 行/1,423 字符不变，`rowid` 1..96。
- 旧用户数未减少：QQ 2 → 3，iLink 3 → 4（新增为合成用户）。

`outbound_parts` 的 body 在任务完成后被 `journal.finish` 正常清空，accepted 状态与 receipt 关系保留；回复正文已进入 `turns`。`task_commits.committed=1`；`outbound_parts`/`task_commits` 无孤儿外键；`inbound_tasks.message_key` 对 synthetic chat 仅 1 行。

## 配置、人格、WAL 兼容性

- **人格**：旧程序和候选对生产 `roles/` 全量解析结果一致：`default` v1、`ace_taffy` v2、`shen_jianwei` v13；文件哈希见 JSON。`shen_jianwei` 是有限视角角色，运行时需要生产私有剧情库；为不复制私有剧情，HTTP 运行时只加载 `ace_taffy`（非私有），但**全量 persona 仍由旧/候选双方解析**。
- **配置**：生产 `model-profiles.json` 1 provider/1 profile，旧/候选均解析成功；`dual.json` 旧/候选解析结果一致；`reply-delivery.json` 复制并在 Demo 运行时实际读取。均为兼容，无需反向迁移。
- **WAL**：备份无 WAL；候选/旧程序以 `journal_mode=wal` 打开；候选关闭时 WAL 有已提交帧，旧程序成功恢复；旧 `inspect` checkpoint 后无 `-wal`/`-shm`，`integrity_check=ok`。最终 schema 摘要候选 = 旧程序回退读取 = 最终，均为原值。
- **反向迁移**：schema 无新增/删除/修改对象（`removed=[]`、`changed=[]`、`added=[]`），`inverse_migration_required=false`。若未来出现 schema 差异，脚本会在 `verify_schema` 以具体对象名单失败，而不是直接恢复旧库。

## 命令与退出码

顶层演练命令（2026-12-06 21:37 CST，退出码 **0**）：

```bash
.venv/bin/python scripts/s238_migration_rollback_drill.py run \
  --report docs/validation/D16-S238-migration-rollback-drill.json
```

演练内部子进程（JSON `commands`）：

```text
identity old / candidate                     exit 0
inspect old-read-copy qq / ilink             exit 0
inspect candidate-open qq / ilink            exit 0
inspect old-config qq / ilink                exit 0
inspect candidate-config qq / ilink          exit 0
inspect old-after-candidate qq / ilink       exit 0
inspect old-final qq / ilink                 exit 0
candidate-core SIGTERM                       exit -15（优雅关闭后 uvicorn 重抛信号）
old-core SIGTERM                             exit -15（同上）
```

本机验证：

```text
.venv/bin/ruff check scripts/s238_migration_rollback_drill.py          passed
.venv/bin/ruff format --check scripts/s238_migration_rollback_drill.py passed
.venv/bin/python -m pytest -q \
  tests/test_unified_core_v2.py tests/test_durable_v2.py \
  tests/test_d13_unified_fastapi.py tests/test_d11_round_four.py \
  tests/test_context_memory.py tests/test_agent_tools.py
64 passed in 11.27s
```

## 限制与未覆盖项

1. **未启动真实 QQ/iLink 适配器，未做手机收件。** 本轮是迁移/回滚硬关卡，不是生产切换；生产 Core/适配器全程运行未重启。
2. **DemoModel 不是真实 Provider。** 无真实模型请求、无付费、无搜索/工具调用；真实模型矩阵另项验收。
3. **有限视角人格运行时未加载。** `shen_jianwei` 需要生产私有剧情库；为避免复制私有内容，仅做旧/候选双方解析兼容验证，HTTP 运行时用 `ace_taffy`。
4. **工作树在本轮期间有并发未提交改动**（非本演练产生）：`src/bigfatfish/sillytavern.py`、`scripts/d16_pi_provider_acceptance.py`、`scripts/d16_core_acceptance.py`、`tests/test_d16_http_acceptance.py`、`tests/test_sillytavern_native_real.py`。本轮使用 HEAD `194145b` 的代码与当时工作树；数据库 schema/journal/migration 与旧程序逐字节一致，Demo 走 Legacy 路径，不触达上述 SillyTavern 改动。发布前应以最终固定提交重跑本脚本。
5. **实际 Core app 无 Git commit 元数据**，只能以实际 app 目录/venv/包哈希作为身份；不能用适配器 release 替代。
6. 演练副本默认删除；未保留数据库、聊天或密钥。JSON 仅含计数、哈希、合成 ID、长度和脱敏路径。

## 产物

- `scripts/s238_migration_rollback_drill.py`：可重复执行器；`inspect` 子命令由旧/候选 venv 分别导入各自 `bigfatfish`。
- `docs/validation/D16-S238-migration-rollback-drill.json`：234 项断言、全部表计数、schema 摘要、命令退出码、回滚读取状态、配置/人格/WAL 证据。
- 本文档：人工可读结论与限制。
- 未提交 Git。
