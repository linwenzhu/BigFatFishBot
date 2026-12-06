# BigFatFishBot 大肥鱼机器人

在微信私聊中使用 DeepSeek。每个用户独立审批、授权存储、保有对话和长期偏好。机器人由 Python 3.12 和 SQLite 运行，可在 macOS 启动或部署到 Linux systemd。

## 普通账号目标

项目目标是好友直接添加独立的普通微信号或普通 QQ 号，在原生私聊收取 DeepSeek 回复。普通 QQ 测试小号已通过两位好友的手机私聊收发，普通微信号仍待真人验收。下面的 ClawBot 和微信客服是现有独立渠道。普通账号候选、阻塞和测试条件见 [渠道可行性](docs/channel-feasibility.md)。

本机 iLink 的单用户真实对话和后台运行已验收。第二个微信账号已完成异主扫码、审批、隐私同意及长轮询连接。完整状态见 [微信多人验收](docs/wechat-multiuser-acceptance.md) 和 [单用户验收与本机运维](docs/wechat-live-acceptance.md)。

## V2 统一后端开发版

在本机运行 FastAPI Core 和独立的 iLink / OneBot 11 渠道适配器。V2 使用全新的专用数据目录，沿用原有审批、隐私同意、人格及长期记忆。各平台的身份、聊天历史和记忆独立。普通 QQ 小号已使用隔离 V2 实例验证两位好友的状态命令。真实 QQ 的 DeepSeek 聊天仍待测试。

```sh
uv sync --locked
umask 077
export BFF_V2_ILINK_TOKEN="$(openssl rand -hex 24)"
export BFF_V2_QQ_TOKEN="$(openssl rand -hex 24)"
uv run --locked bigfatfish-v2 core --data-dir /path/to/v2/core --demo
```

健康检查使用 `curl -fsS http://127.0.0.1:8810/health`。需要真实模型时去掉 `--demo`，增加 `--env-file /path/to/v2/core.env`，使用隔离的权限 0600 配置。配置测试 iLink 账号时先执行 `uv run --locked bigfatfish-v2 ilink-login v2-test --data-dir /path/to/v2/ilink`，再在继承相同渠道令牌的进程运行 `uv run --locked bigfatfish-v2 channel ilink --data-dir /path/to/v2/ilink`。iLink 测试使用单独授权的账号，任何一个账号只能由一个进程轮询。

QQ 适配器运行 `uv run --locked bigfatfish-v2 channel qq --data-dir /path/to/v2/qq --bot-id TEST_QQ_NUMBER --onebot-url ws://127.0.0.1:33001`。同一进程还需设置与网关匹配的 `BFF_V2_ONEBOT_TOKEN`，它与 Core 使用的 `BFF_V2_QQ_TOKEN` 各自独立。在真实网关接入前，可运行下面的测试体验模拟的两渠道收发、用户审批与人格隔离。

```sh
uv run --locked pytest -q tests/test_unified_core_v2.py
```

[Core 接口与数据隔离](docs/design/D05-unified-core-v2.md) · [测试与实际运行记录](docs/validation/D05-unified-core-v2.md) · [普通 QQ 备用路线实测](docs/validation/D06-qq-alternate-routes.md)

### V2 发布候选与管理后台

### D16 Pi Agent Runtime 候选

Pi Agent Core 1.8.0 以常驻 Node Worker 接入，Python 保留模型预算、工具权限、记忆和人格。项目默认 `AGENT_RUNTIME=legacy`，Pi 未启用；需要 Node >=22.19、在 `runtimes/pi` 执行 `npm ci`，并通过管理台 Agent Runtime 页面显式切换。配置示例见 `deploy/d16-pi-runtime.env.example`，设计与验收见 [D16 设计](docs/design/D16-pi-agent-runtime.md) / [D16 验收](docs/validation/D16-pi-agent-runtime.md)。



独立运行环境可通过 [QQ 后台管理](docs/design/D07-qq-integration.md) 生成 macOS LaunchAgent。Linux 使用[候选 systemd 服务](deploy/bigfatfishbot-v2@.service)。已有独立 V2 数据库可先按[迁移与回滚说明](docs/design/D09-unified-production.md)在副本上从 SQLite v9 升级至 v10。

`npm --prefix web ci && npm --prefix web run build` 构建管理台。为 V2 Core 配置独立的 `BFF_V2_ADMIN_KEY`，追加 `--admin-dist /absolute/path/web/dist` 后访问 `http://127.0.0.1:8810/admin/`。管理台包含服务状态、脱敏用户、人格、任务、费用与审计。参见 [Web 验收](docs/validation/D10-admin-web.md) 和 [可靠性边界](docs/validation/D08-message-reliability.md)。

管理台支持用户名密码登录（默认用户名 `admin`）。在 Core 数据目录初始化或修改密码：

```sh
/path/to/app/.venv/bin/bigfatfish-v2 admin-password \
  --auth-file /path/to/state/admin-auth.json
```

密码至少 12 位，交互式输入，不进入 shell 历史或日志。认证文件与会话文件均为 0600；勾选“记住登录”有效 30 天，未勾选为 12 小时浏览器会话。旧 `BFF_V2_ADMIN_KEY` 的 `credential` 登录继续保留给运维脚本。详见 [D16 管理台登录验收](docs/validation/D16-admin-auth.md)。

## 选择现有微信入口

| 入口 | 好友如何使用 | 服务端所需 |
| --- | --- | --- |
| 微信客服 | 点开同一个客服链接或扫同一个客服二维码，在微信私聊里先发消息 | 企业微信管理员配置 API 权限、客服账号、可信 IP 和公网 HTTPS 回调 |
| 微信 ClawBot | 每位好友单独扫码，随后打开自己微信里的「微信 ClawBot」会话 | 用户有 ClawBot 功能，同一进程运行多个账号，无需公网回调 |

给你的个人微信账号发送普通好友消息不会触发机器人。希望分享一个入口时，选择微信客服。两个渠道可以同时开启，同一个人在不同渠道拥有各自独立的审批和记忆。参见 [微信接入调研](docs/wechat-research.md)。

## macOS 本地启动

在项目目录运行以下命令。将真实 Key 写进本地 `.env`，文件权限需为 0600。

```sh
uv sync --locked
umask 077
cp -n .env.example .env
chmod 600 .env
./scripts/init-db.sh
uv run --locked bigfatfish model-probe
```

`model-probe` 发起一次计费很小的真实请求，只打印模型和 token 数。没有 Key 时可先用离线模式体验本地流程及文件写入。

```sh
./scripts/start-macos.sh --channel console --demo
```

在终端依次输入 `/help`、`/consent`、一条聊天消息和 `/quit`。演练数据位于 `data/demo`。

### iLink 授权

1. 运行 `uv run --locked bigfatfish ilink-login owner`。用自己的微信扫描终端二维码，在手机上确认授权。若微信手机端显示验证码，将数字输入终端。
2. 运行 `./scripts/verify-wechat.sh --channel ilink --alias owner`。在手机微信的「微信 ClawBot」会话发送 `/ping`。应收到 `pong` 和申请编号。验证模式只回复 `/ping`，消费渠道更新并保存游标。停止验证模式后再运行机器人。
3. 将自己的编号填入 `.env` 的 `ADMIN_IDS`，使用 JSON 数组格式。运行 `./scripts/start-macos.sh --channel ilink`。
4. 为第二个微信账号运行 `uv run --locked bigfatfish ilink-login friend1 --other-owner`。运营者先用已开通微信支付实名的微信扫描第一张码，好友再扫描第二张码。需要主动请求手机验证码时附加 `--require-pin`。凭证保存后，已运行的新版服务自动连接新增账号。
5. 若日志出现 `ilink_session_expired`，根据 `account_alias` 使用原别名重新扫码。同一别名仅能续期同一平台账号。若平台不向该好友提供 ClawBot 授权，可配置微信客服作为共享入口。

### 微信客服共享链接

1. 企业微信管理员在管理后台创建或选择「微信客服」账号，开启 API 管理。准备企业 ID、客服 Secret、客服账号 ID、事件回调 Token 和 EncodingAESKey。在允许的应用或接口配置中授权该客服账号，按后台要求配置服务器的公网出口可信 IP。
2. 把值分别填入 `WECOM_CORP_ID`、`WECOM_SECRET`、`WECOM_ACCOUNT_IDS`、`WECOM_CALLBACK_TOKEN` 和 `WECOM_ENCODING_AES_KEY`。`WECOM_ACCOUNT_IDS` 使用 JSON 数组。
3. 将公网 HTTPS 的 `/wecom/callback` 转发到 `127.0.0.1:8080`，可参考 [Caddy 配置](deploy/Caddyfile.example)。仅转发回调路径，关闭该路径的访问日志，避免记录签名和回调参数。启动 `./scripts/verify-wechat.sh --channel wecom`，随后在企微后台保存回调配置。
4. 从微信客服后台获取客服链接或二维码并发给好友。企业需要让客服账号保持在 API 可回复的接待状态。用两台手机打开同一客服入口，各自发送 `/ping`，应分别收到 `pong` 和不同的编号。
5. 把你的编号加入 `ADMIN_IDS`。退出验证模式，运行 `./scripts/start-macos.sh --channel wecom`。需要同时连接 ClawBot 时改为 `--channel both`。

微信客服每次用户开口后最多可发送 5 条，回复窗口通常为 48 小时。机器人按 UTF-8 字节分段，最多发送 5 段，超出时在末尾标注。第一版处理文字消息。iLink 与微信客服的真人验收结果见 [测试报告](TEST_REPORT.md)。

## 审批、同意和命令

好友在私聊发 `/status`，把返回的编号给你。作为管理员，在自己的机器人私聊中使用 `/allow <编号>`。好友阅读隐私说明并发 `/consent` 后即可聊天。首次直接输入 `/consent` 会先返回说明，再输入一次才会记录同意。管理员自己的聊天也需要存储同意。

| 命令 | 用途 |
| --- | --- |
| `/help` | 查看命令和数据处理说明 |
| `/status` | 查看申请编号、准入和存储同意 |
| `/consent` | 同意存储并启用聊天 |
| `/reset` | 清空当前人格的近期对话、工作记忆与对话衍生状态 |
| `/forget` | 删除所有人格的个人对话、记忆、状态、选择和用量，撤回存储同意 |
| `/model` | 显示当前模型，由环境变量配置 |
| `/usage` | 查看个人用量 |
| `/users [页码]`、`/allow <编号>`、`/block <编号>`、`/usage all` | 管理员查看、审批、封禁和全局用量 |

应用先校验管理员编号再执行命令。好友数据按渠道、机器人账号和发送者隔离。连续文字合并后作为一次处理，同一用户依到达顺序执行，不同用户可同时处理。用户发送的内容在同意之前不会保存为聊天记录或发给 DeepSeek。审批和去重保留必要的派生标识，去重记录保留 7 天，访问控制状态在 `/forget` 后继续有效。日志记录事件和错误类型。

## 人格系统

系统提供 `default` 助手，保留 `PERSONA` 环境变量的文字设定。将角色 JSON 放进 `PERSONA_DIR` 指定的目录后，管理员可用 `/persona-admin reload` 校验并重新加载。配置至少包含稳定的 `id` 和显示 `name`。正整数 `version` 默认是 1，修改同一角色时提高版本号。其余创作字段可先留空。两个人格 `test-brief` 和 `test-story` 只在 `PERSONA_TEST_MODE=true` 时可见。

| 命令 | 用途 |
| --- | --- |
| `/personas` | 列出当前可用人格 |
| `/persona`、`/persona info`、`/persona help` | 查看当前人格、公开简介与版本、使用说明 |
| `/persona <人格ID>`、`/persona default` | 切换或恢复默认助手 |
| `/persona-admin list`、`/persona-admin enable <人格ID>`、`/persona-admin disable <人格ID>`、`/persona-admin reload` | 管理员查看、启停及重载 |

用户需先获准并同意数据处理，再为自己切换。切换会排在同一用户的在途回复之后，历史及状态留在原人格。当前人格被禁用或缺失时，聊天临时使用默认助手。重新启用后可继续原人格。管理员把配置维护在服务端，私聊命令只能管理启用状态和重载。默认助手始终可用。

`/reset` 清空当前人格的近期对话、工作记忆及对话衍生状态，保留长期记忆和已有的授权剧情。`/forget` 删除所有人格的对话、摘要、偏好、状态、选择和个人用量，并撤回存储同意。按既有备份保留策略处理历史备份。

```sh
uv run --locked bigfatfish persona-import ./角色工作簿.xlsx --output ./新角色.json --report ./导入报告.json
```

命令仅读取工作簿。空白模板会生成校验报告，至少填写人格 ID 和显示名才会输出配置。升级可加 `--previous ./上一版角色.json` 校验 ID 一致及版本递增。文件输出使用新路径。工作簿、正式角色配置和生产数据库请保存在项目仓库之外。见 [人格设计、字段映射与数据库回滚](docs/persona-system-design.md)。

### 第二阶段 人格编译、调试和评估

作者先填写原模板中的自然语言。编译器把原文和单元格出处保存在草稿，提炼核心与语言字段，并列出待审规则、缺项和冲突。浏览草稿后可逐项 `--accept <建议ID>`；确认全部建议再使用 `--accept all`。正式角色文件仍由创作者审核及发布。

```sh
uv run bigfatfish persona-compile ./角色工作簿.xlsx --draft ./草稿.json
uv run bigfatfish persona-review ./草稿.json --approve --accept all --output ./已审角色.json
uv run bigfatfish persona-debug ./已审角色.json --sample '这是一个虚构测试话题'
uv run bigfatfish persona-eval ./已审角色.json ./测试工作簿.xlsx --output ./评估.json
```

调试和评估默认在本地运行。评估可以加 `--live` 调用 DeepSeek，或用 `--replies` 读已授权的测试样本。可选 `--judge` 的分数只供复核。已编译角色支持本地中文知识检索、情绪及关系事件和自然分段。状态建议需要出处、允许事件和程序限幅。

线上聊天和记忆压缩共用持久的模型请求及 Token 额度。同一数据库的所有账户合计可启用金额上限。金额使用一致币种的百万分之一单位，在 `.env` 设置输入、输出每百万 Token 价格与每日限额。以北京时间划分日期，默认开启请求及 Token 限额，金额限额需运营者配置。若模型收费结果不明确，保留请求前的预留。评估使用自己的独立库及预算。详见 [编译](docs/persona-compiler-design.md)、[Prompt 与检索](docs/persona-prompt-design.md)、[状态规则](docs/persona-emotion-design.md)、[评估](docs/persona-evaluation.md)。

### 第三阶段 角色上下文与分层记忆

新编译角色默认使用角色卡、世界书、近期会话和分层记忆，由模型理解角色的情绪和关系。可用 `state_mode: "narrative"` 启用带出处、会过期的自然语言情境，或设为 `"rules"` 使用旧数值规则。旧 JSON 中显式配置规则的角色继续按规则运行。作者仍用自然语言填写 Excel，编译和审核结果会列出每个原字段的运行路径。

原创角色可通过 `roleplay` 使用固定角色、关系、私聊场景、口吻、多轮示例及独立提醒。默认助手继续走原提示词路径。 [VERA V6 组装和对照验收](docs/validation/VERA-v6-roleplay.md)

- `/remember [键=]内容` 保存当前人格的确认事实，重复内容会去重。
- `/memories [页码]` 查看当前人格记忆及来源类型。
- `/memory pin|unpin|delete <编号>` 管理条目。`/memory correct <编号> 新内容` 更正确认事实。
- `/reset` 清近期对话、工作记忆和自然语言情境。`/forget` 删除所有人格的个人数据并撤回同意，匿名全局用量保留到日账本到期。

[第三阶段合成对照实验](docs/persona-context-experiments.md) 记录 B 的世界书和分层记忆收益，以及自然语言状态和显式规则的开销与限制。

### 第四阶段 记忆可靠性和角色有限视角

- 召回检查当前用户、当前人格的全部有效记忆。使用 `/memory source <编号>` 查看稳定事件来源。更正与删除沿已知来源链处理；旧版来源不足或涉及全部近期历史时会先显示影响并请求确认。见 [检索、备份与回滚](docs/persona-memory-reliability.md)。
- 聊天事件可保存双方讨论、约定、虚构剧情和有证据的猜测，个人确认事实独立保存。用户撤回同意后，旧的在途归档无法再次写入个人资料。
- 有限视角角色把私人剧情库保存在独立的 `PLOT_DIR`，经有权限的本地运营者记录线索后才可揭晓。具有作者专用数据的工作簿会被普通导入、编译和评估入口阻止。见 [角色知识分层](docs/character-knowledge-design.md) 和 [剧情证据配置](docs/hidden-plot-design.md)。

第四阶段验收采用临时数据库与合成角色。正式角色导入及面向真人的体验验收另行安排。见 [测试报告](TEST_REPORT.md)。

### 第五阶段 VERA 与自然剧情证据

正式沈见微在本机私有配置下完成隔离加载。日常对话可以提供用户角色自述和待核线索，作者授权入口仍用于可信的证据及关键揭晓。长消息归档按预算分段，游标持久化，常规未处理内容留待后续归档。

角色原文、作者剧情和实际评估回复通过私有目录交付。试运行命令及提交说明见 [角色导入](docs/vera-character-import.md)、[知识分类](docs/vera-knowledge-visibility.md) 和 [验收](docs/vera-acceptance-report.md)。

### 第六阶段 VERA 真人试运行

正式角色 V2 已在独立工作树准备。剧情支持保留用户坦白和多轮线索，在作者授权范围内当轮更新视角。运行日志记录版本、上下文分层用量、模型延时及归档积压。

[微信试运行操作指南](docs/vera-live-trial.md) · [已知问题](docs/vera-known-issues.md) · [发布版角色 JSON](characters/vera/shen_jianwei.json) · [发布版 Excel](characters/vera/VERA-runtime-approved.xlsx)

### 第七阶段 统一人格平台

候选版把默认助手、私有人格、记忆和有限视角放在同一应用。额外的质量反馈需要单独同意。角色意图和动态剧情通过 `EXPERIMENTAL_DIRECTOR` 单独开启。

[发布候选](docs/unified-persona-release.md) · [架构与管理](docs/unified-persona-architecture.md) · [双库迁移和统一后台](docs/unified-database-migration.md)

## Linux 部署

在支持 systemd 的 Linux 服务器上安装可供系统用户运行的 Python 3.12 与 uv。克隆本仓库到部署目录，再执行：

```sh
sudo env "PATH=$PATH" ./scripts/deploy-linux.sh
sudoedit /etc/bigfatfishbot/bot.env
sudo systemctl enable --now bigfatfishbot@wecom.service
sudo journalctl -u bigfatfishbot@wecom.service -f
```

服务账号为 `bigfatfishbot`，应用位于 `/opt/bigfatfishbot`，运行数据位于 `/var/lib/bigfatfishbot`。服务名的实例参数可选 `ilink`、`wecom` 或 `both`。同一数据目录只启动一个实例。用 `ilink` 或 `both` 时先扫码，已有同一目录下的服务需先停止。

```sh
sudo -u bigfatfishbot env DATA_DIR=/var/lib/bigfatfishbot \
  /opt/bigfatfishbot/.venv/bin/bigfatfish ilink-login owner
```

部署后先用两部手机执行真实验收。两账号各发一条标记消息，确认回复与记忆互不串线。再检查审批、同意、长回复、`/forget`、重启续传以及停机后的再次连接。企业微信配置了 HTTPS 代理时，内部可用 `curl --fail http://127.0.0.1:8080/healthz` 检查 HTTP 监听。

## 备份和运行维护

macOS 运行 `./scripts/backup-db.sh`，或传入自定义的备份文件路径。可以在机器人运行期间完成 SQLite 一致性备份，脚本校验完整性并原子生成权限为 0600 的文件。Linux 可用服务账号执行：

```sh
sudo -u bigfatfishbot env DATA_DIR=/var/lib/bigfatfishbot \
  /opt/bigfatfishbot/.venv/bin/bigfatfish backup \
  "/var/lib/bigfatfishbot/backups/bot-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"
```

建议由管理员按使用场景设置备份保留周期，例如 7 天。旧备份会保留创建时存在的数据。恢复时先停止服务，把现有数据库及同名 WAL/SHM 移到私有归档位置，再以 0600 权限和正确服务账号所有权将备份复制为 `bot.sqlite3`，确认完整性后启动服务。凭证和渠道断点存放于数据目录的独立子目录，应单独加密保管。数据库和备份包含聊天内容，依赖系统文件权限和磁盘保护。

处理在入站去重记录持久化后开始，渠道游标在处理完成后写入。若进程恰好在模型或平台调用期间中断，部分消息可能需要用户重发。该策略限制重复推理和重复发送。网络接收错误会退避，发送失败会记录错误并停止后续分段，避免向用户连发不完整回复。升级前停止服务并备份数据库。

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
```

## Agent 工具和来源

本地工具支持计算、现实日期和时区、当前人格记忆及可见世界书。使用 /tools 查看，/calc 计算，/time 查时间，/timezone 配置时区。联网默认关闭。服务端设置 AGENT_WEB_ENABLED=true 后，可用 /search 提交公开问题，或发送明确要阅读的公开链接。/web off 关闭自动搜索，显式搜索仍经过权限和隐私校验。/sources 查看本人格最近一次的检索来源，/sources save 编号 可保存选定参考。管理员可用 /tools admin 查开关、额度和失败统计。

工具阶段引入的 SQLite v8 迁移会先备份，再保留原有账号、人设、聊天及剧情数据。操作方式见 [Agent 工具和升级回滚](docs/agent-tools-design.md)。真实 API 结果和真人微信待验收项见 [验证报告](docs/agent-tools-validation.md)。

### 搜索供应商

默认兼容 DeepSeek Native Search 与本地安全网页读取，全局联网关闭。获批准后可设置 AGENT_SEARCH_PROVIDER=deepseek_rest、AGENT_REST_ENABLED=true 和 AGENT_REST_DAILY_COST_MICROS，使用独立 Search API。程序将已授权的正常角色上下文用于正式回复。供应商只收到公开查询。

/search 刷新 关键词 可以忽略缓存。搜索后可追问同一公开产品的价格或版本。/sources 展示模型实际引用且程序核验编号的来源。/tools admin 展示工具耗时、供应商请求和费用。 [技术调研](docs/research/R01-web-search.md) · [实施方案](docs/design/D01-web-search.md) · [实际验收](docs/web-search-validation.md)

联网回复作为短期对话按用户与人格隔离，重启后可继续理解最近一次联网回复，默认 30 分钟到期。有效引用不足时会明确提示无法核实。VERA 工具配置升级为 v4。正式配置、维护窗口及回滚见 [发布准备](docs/validation/D01-release-readiness.md)。

### D01 正式发布

2026-11-30 正式后台已运行主分支版本 551a6c6，数据库 SQLite v9，VERA v4。DeepSeek 独立 REST 搜索已启用，日费用上限 0.10 美元。三个 iLink 账号在部署和重启后均已连接。真人消息验收命令和回滚步骤见 [D01 发布验收](docs/validation/D01-release-readiness.md)。

### TAFFY V1 Hybrid 候选

`ace_taffy` 是以永雏塔菲公开角色为原型的非官方 AI 演绎，使用常规形态和熟悉网友的私聊设定。私有人格由管理员按账号授权，角色分层记忆和近期对话沿用现有隔离机制。候选可通过独立终端或经批准的试聊账号验证。 [设计与来源](docs/design/D03-taffy-v1-hybrid.md) · [实测及试聊](docs/validation/TAFFY-v1-hybrid.md)

## D11 对话引擎研究

D11 在独立分支比较现有对话引擎、SillyTavern、MaiBot 和 SparkCore。合成用例、角色转换及捕获脚本位于 [研究目录](research/dialogue_quality/README.md)。当前证据和后续门槛见 [D11 验收](docs/validation/D11-conversation-engine.md)。

D11 第二轮已完成真实四组对照和定向消融。用量、失败样本口径和人工选型门槛汇总在 [D11 第二轮验收](docs/validation/D11-dialogue-round2.md)。

D11 第三轮完成 12 题人工偏好盲评。现阶段保留 Legacy，SillyTavern 优先进入后续独立留出验收。独立实验使用私有预算台账。按人格选择引擎、超时、统一额度及管理回退的接口已加入候选，当前默认注册 Legacy。 [第三轮结果](docs/validation/D11-dialogue-round3.md) · [留出与长对话计划](docs/validation/D11-holdout-and-long.md)

D11 第四轮新增 SillyTavern 双人格候选。运行时为可选依赖，Default 保持 Legacy。候选支持每人格参数、作者注、世界书与受控试用。 [隔离部署与回退](docs/design/D11-sillytavern-integration.md) · [第四轮真实实验](docs/validation/D11-dialogue-round4.md)

D12 的 TAFFY v2 位于 `characters/taffy/v2/ace_taffy.json`，与 v1 共用人格 ID。新版本直接加载已固定的上游 Skill，微信与 QQ 默认同步开发、测试和发布，继续使用各自的授权、数据库和记忆。 [原版 Skill 适配](docs/design/D12-taffy-skill.md) · [双端正式发布及回退](docs/validation/D12-dual-channel-release.md)

TAFFY 和 VERA 日常聊天采用短句分片。两端的短句间隔和长度偏好由本机管理台「人格管理 → 消息样式」统一配置。 [发送机制与回退](docs/design/D12-sentence-delivery.md)

D13 使用 `bigfatfish-v2 core --dual-config <d13-state.json>` 同时管理两个 SQLite。微信 iLink 和 QQ OneBot 分别使用 `bigfatfish-v2 channel`。Vue 管理台由 Core 同源提供，角色和模型配置只加载一套。各渠道继续使用独立用户、授权、预算和私有剧情目录。[D13 架构](docs/design/D13-unified-fastapi.md) · [部署与回退](docs/validation/D13-migration-rehearsal.md)

### D14 质量管理

在本机管理台的「质量管理」可查看趋势、审核案例和下载 JSON、JSONL、CSV 或 XLSX。用户可用 `/quality consent` 自愿开启独立的 30 天质量记录，用 `/good [原因]`、`/bad [原因]`、`/feedback 内容` 或 `/rewrite 理想回复` 评价当前人格的最近一轮。`/quality withdraw` 删除相应语料、反馈和派生候选。已经导出的本地副本由持有者按同样期限保管及删除。

默认导出只含元数据。查看详情或导出单一授权用户的正文会留审计。候选修改先经人工审核及对照测试，再随双渠道版本发布。表达检索原型仅在隔离环境运行。[质量管理](docs/design/D14-quality-platform.md) · [隐私](docs/validation/D14-privacy.md) · [验收](docs/validation/D14-quality-platform.md)

### D14-M 基础模型试用

统一 Core 可配置 `MODEL_PROVIDER=deepseek` 或 `kimi`。Kimi 标准版用 `KIMI_BASE_URL=https://api.moonshot.ai/v1`、`KIMI_MODEL=kimi-k3.1-pro` 及本机 0600 配置中的 `KIMI_API_KEY`。两端各用户可用 `/model consent kimi` 同意向当前 Kimi 发送授权上下文，用 `/model withdraw kimi` 撤回。管理台「模型配置」统一查看模型、费率和用量，目录测试和切换需解锁对应开关并确认。[配置与回退](docs/design/D14-kimi-model-provider.md) · [试用验收](docs/validation/D14-kimi-model-trial.md)

## VERA Daily Writer W1

隔离的文学创作原型用当前用户与沈见微之间的相处作为叙事中心。先以合成材料验证，默认使用 FakeModel。命令从仓库根目录运行。

```bash
uv run python scripts/vera_daily_writer_w1.py --dry-run
uv run pytest -q tests/test_vera_daily_writer_w1.py
uv run python scripts/vera_daily_writer_w1.py --out /tmp/vera-w1-offline-review
```

预览编译 5 题×4 组，不读密钥。第三条命令生成合成盲评 JSON 和独立解盲映射。可用 `--input` 读同契约的本地合成 JSON 或 JSONL，`--blind-seed-file` 复用同一专用种子重现匿名和排序。输出目录需私有。用一个未运行过的输出目录重新演练 Fake，旧实验同一文章 ID 会拒绝重跑。

真实试验只在批准费用及合成材料外发后运行，提供本机独立 0600 凭证环境文件和明确预算。以下命令展示本轮提出的待批参数。

```bash
uv run python scripts/vera_daily_writer_w1.py --paid \
  --approve-paid --approve-synthetic-egress --budget-micros 589440 \
  --profile-id kimi --model-id kimi-k3.1-pro \
  --env-file /path/to/private/w1-kimi.env --out /path/to/private/w1-pilot-reports
```

付费试验使用锁定的两组素材、四种写作配置和固定专用账本。若某次失败，保留费用与状态以供审查。

[方案和数据契约](docs/design/VERA-daily-writing-w1.md) · [源码研究](docs/research/VERA-W1-skill-source-review.md) · [验收、盲评和费用申请](docs/validation/VERA-W1-validation.md)
