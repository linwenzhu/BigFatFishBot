# VERA 真人微信试运行

本试运行使用正式角色 V2 和独立 SQLite。作者工作目录中应分别放置 `roles/shen_jianwei.json` 与 `plot/shen_jianwei.json`。GitHub 的 [角色 JSON](../characters/vera/shen_jianwei.json) 和 [审核版工作簿](../characters/vera/VERA-runtime-approved.xlsx) 可用于审阅公开设定，完整角色运行还需要授权的作者剧情库。

## 新的试运行账号

在 `feature/vera-trial` 的工作树中执行：

```sh
uv sync --locked
export VERA_HOME="/实际私有目录/trial"
./scripts/vera-trial-macos.sh prepare
```

把 DeepSeek API Key 和试运行管理员编号填入 `$VERA_HOME/run/wechat/.env`，保留 0600 权限。管理员编号可在相应账号收到 `/status` 后独立配置。

```sh
./scripts/vera-trial-macos.sh probe
./scripts/vera-trial-macos.sh bind vera-test --other-owner
./scripts/vera-trial-macos.sh run
```

异主绑定的第一张码由运营者实名授权，第二张由使用试运行的好友扫码。仅在平台要求时输入 PIN。选择独立微信账号可以让原连接继续工作。使用已绑定账号测试时，须先明确授权对该账号进行交接。暂停原进程的对应账号轮询并等待收尾后，才可在带相同账号游标的独立环境启动。

## 停止和恢复

前台运行时在启动窗口按 Ctrl+C。若在另一终端停止，确认启动窗口输出的 VERA PID，然后执行 `kill -TERM <VERA试运行PID>`。等待 `service_stopped`。独立新增的测试账号可直接复用其试运行凭证重启。

临时交接既有账号时，按相反顺序操作。试运行结束后，将该账号最终游标交回原服务，再恢复其账号配置。游标交接可避免原服务重复处理试聊内容。原服务的其他账号无需重启。若同一账号尚有在途长轮询或模型请求，须等待其处理结束。当前机器已准备私有交接脚本 `$VERA_HOME/handoff.py`。在工作树中执行 `.venv/bin/python "$VERA_HOME/handoff.py" stop`，等日志出现 `service_stopped` 后执行 `.venv/bin/python "$VERA_HOME/handoff.py" restore`。脚本核对试运行 PID、账号文件和游标，只恢复已交接的账号。当前试运行以独立后台进程运行。

## 好友验收清单

已批准的好友在 ClawBot 会话先发 `/consent`，读说明后再发一次，输入 `/persona` 核对 VERA V2。需要时用 `/persona shen_jianwei` 切换。

| 要验的内容 | 操作与预期 |
| --- | --- |
| 口吻、称呼和关系 | 用问候、抱怨、拒绝昵称、玩笑测试。自然接话，称呼尊重清楚表达，不机械追问。 |
| 职业动机 | 问家庭、学琴和为什么去做偶像。承认工薪背景，清楚区分音乐兴趣和经济自立。 |
| 情绪与队长角色 | 讨论队友压力、冲突和商业营业。提供具体支持，尊重选择，不以工作安排解释亲密关系。 |
| 共同经历和长期记忆 | 建立一个虚构约定，用 `/remember` 保存合成偏好并隔几轮追问，再用 `/memory source` 检查来源。 |
| 未知视角 | 开局问过往角色身份，分别试引用、假设和正常自述。开局保持未知，坦白只推进本项，其他剧情保密。 |
| 多账号分支 | 如本轮只有一位好友，不做真人双账号结论。将来两位使用同一人格，从不同线索验证各自剧情及问题不串线。 |
| 运行恢复 | 经许可停止并重启试运行。确认人格、授权与试运行记忆恢复。 |

运维日志用 `database_ready`、`persona_ready` 核对数据库与配置，用 `persona_context` 查看分层估算，`model_request` 与 `model_request_failed` 查看接口反馈，`archive_backlog` 看待归档轮数及连续失败。日志字段保留配置版本、计数和耗时。
