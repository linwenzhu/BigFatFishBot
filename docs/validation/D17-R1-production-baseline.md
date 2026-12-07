# D17-R1 生产基线与源码一致性验收

执行阶段：R101（DSH）。本轮只读核验、推送生产源码基线、工单一致性检查、QQ 登录诊断。**未执行 R201–R204、S06/S08/S09；未切换生产、未修改权威数据库、未调用付费模型、未发送消息。**

## 1. 结论

- 实际运行生产 release：`450ed00b`。
- 完整源码提交：`450ed00b69deb935bbc55888e919be9224a9dbb6`。
- 已推送独立基线分支：`dsh/w5-production-baseline`，指向同一 SHA。
- GitHub commit / branch API 均返回 200；此前任务书记录的 422 已消除。
- 生产工件与源码树核对：154 个 `src/bigfatfish`、`runtimes/pi` 文件逐一比对，0 缺失、0 内容不一致；7 个维护/构建脚本按候选构建器设计排除；工件 manifest 547 项全部通过。
- W5 写作 Skill 1.1.0、Kimi/Mistral 手动模型选择、Mistral 独立授权、W4 历史版本兼容及近期热修复均在基线中。
- QQ 当前 online、backlog 0；此前 12:57 前的 `onebot_disconnected` 已自愈恢复。诊断与复现方法见第 5 节。

## 2. 实际生产证据

```text
Core LaunchAgent：releases/450ed00b/launchd/com.bigfatfishbot.w4.core.plist（running）
Core 进程：450ed00b/app/.venv/bin/python -m bigfatfish.unified.cli core
Core 地址：127.0.0.1:8810
QQ Adapter：releases/65fc27b2（running）
iLink Adapter：releases/65fc27b2（running）
ARTIFACT.git_sha：450ed00b69deb935bbc55888e919be9224a9dbb6
MANIFEST：547 项，SHA-256 12af04b37491b6c53527bab0b938413cbfdec3353531ebc3ffbe983f16c42e39
DB user_version：QQ=11，iLink=11
QQ：users=3，turns=62，dw_material=374，dw_articles=2，dw_jobs=2，dw_usage=3，dw_provider_grants=1
iLink：users=3，turns=37，dw_material=2，dw_articles=1，dw_jobs=1，dw_usage=0，dw_provider_grants=0
```

配置只读核验：

- 普通聊天：DeepSeek + Pi；Runtime `active=pi`、`effective=pi`、fallback false
- 写作 Skill：1.1.0；Kimi 中国区默认 `kimi-cn`
- Mistral：`mistral-large-4`，manual-only，独立授权；库中有 1 条 QQ provider grant
- 预算：单篇/单用户/每日均 5,000,000 CNY micros；每日 3 请求
- 自动任务：`auto_enabled=false`；文章投递：开启
- iLink online、backlog 0；QQ online、backlog 0、accounts 1
- 未输出用户身份、聊天正文、凭证、cookie 或私有配置路径内容

## 3. 提交来源与推送

| 项目 | 值 |
|---|---|
| 生产源码 SHA | `450ed00b69deb935bbc55888e919be9224a9dbb6` |
| 父提交 | `eaf0d02ed5d973dce1cd5f825ed8a5f299379b30` |
| 本地分支 | `dsh/vera-w5-production` |
| 远端基线 | `dsh/w5-production-baseline` |
| 远端 URL | `https://github.com/linwenzhu/BigFatFishBot.git` |
| baseline 远端 HEAD | `450ed00b69deb935bbc55888e919be9224a9dbb6`（已 `git ls-remote` 核对） |
| 提交主题 | Raise Mistral reasoning reserve for long daily material |

相对 `eaf0d02` 仅 2 个文件：

- `src/bigfatfish/daily_writing/mistral.py`：Mistral 推理预留 2,296 → 8,192
- `tests/test_daily_writing_w4.py`：对应输出上限断言与导入

该提交为真实生产热修复，非空提交；未包含 `.env`、Key、数据库、备份、聊天正文、缓存或私有路径。提交历史包含：

- W5 四个提交 `7438bcd`、`dce978d`、`28665d6`、`38d9a88`
- 中国区 Kimi/网关身份修正 `4a1c56a`
- 手动 Kimi/Mistral 模型选择与独立授权 `0acc0542`
- W5-P 文档 `eaf0d02`
- Mistral 预留热修复 `450ed00b`

## 4. 工件/源码一致性

- 对 450ed00b 的 `src/bigfatfish` 与 `runtimes/pi` 共 154 个文件逐一与 release app 比对：0 missing、0 mismatch。
- 7 个排除文件均为构建器有意剥离的维护/验收脚本：`d16_acceptance_ledger.py`、`d16_build_candidate.sh`、`d16_core_acceptance.py`、`d16_deployment_preflight.py`、`d16_drain.py`、`d16_pi_provider_acceptance.py`、`w4_history_import.py`。
- `MANIFEST.sha256` 547 项校验全部通过；`ARTIFACT.json` 的 git_sha 与运行 release 一致。
- W5 文件、`mistral.py`、`dw_provider_grants` schema、`web/src/DailyWritingPanel.vue` 均在基线树中存在。
- 当前 W5 工作树无未提交改动；生产构建不是 dirty build。

## 5. QQ 登录异常诊断与恢复

### 诊断证据

LLBot 容器 `bff-qq-v2-llbot-trial` 运行中，端口 33001/33080；日志出现：

```text
[E] sign [Sign] online authorization or account binding required (cmd=wtlogin.trans_emp)
[E] sign [Sign/error] authorization renewal failed: online authorization or account binding required;
    retry in one minute while authorization remains valid
[W] qq-protocol 获取登录二维码失败: sign failed for wtlogin.trans_emp
```

BigFatFish QQ 适配器对应出现 `onebot_disconnected`，OneBot `get_status` 的 online 为 false。根因是 **LLBot 签名/账号绑定授权需要续期**，不是 Core、写作或本次模型选择改动。

### 当前状态

- 12:57 左右适配器日志出现 `onebot_connected`；当前管理台 QQ online、backlog 0、accounts 1。
- 未发送任何测试消息。

### 恢复步骤

1. 保持 Core 运行，确认容器：`docker ps` 显示 `bff-qq-v2-llbot-trial` running。
2. 打开本机 LLBot 面板 `http://127.0.0.1:33080`，进入账号/登录页，检查签名授权与 QQ 账号绑定状态。
3. 若提示授权续期：按 LLBot 面板的绑定/续期流程完成操作；不要绕过签名或代登录。
4. 若 QQ 仍离线：允许 LLBot 重新获取登录二维码，用已绑定手机 QQ 扫码确认；扫码期间不要重启 Core。
5. 若签名续期后二维码仍失败，重启容器让 LLBot 重新初始化：
   `docker restart bff-qq-v2-llbot-trial`，等待 10–30 秒，再在面板扫码。
6. 若 LLBot 已 online 而 Core 仍 offline，重启 QQ 适配器：
   `launchctl kickstart -k gui/$(id -u)/com.bigfatfishbot.w4.qq`。
7. 只读验证：管理台 overview 的 QQ `online=true, backlog=0`；日志出现 `onebot_connected`。不要用测试消息验证。

## 6. 边界与阻塞

- R1 Gate 已满足：远端 baseline 可核实、实际生产源码完整、无敏感文件、工件与源码一致。
- R201–R204、S06、S08、S09 未启动；等待 ChatGPT 审核本报告并确认 baseline。
- 生产未切换、权威数据库未修改、真实模型/发送为 0。
- QQ 当前已恢复；若再次离线按第 5 节处理，不把历史离线状态描述为双渠道验收通过。
- 生产 Core 仍为 450ed00b；两个 Adapter 仍为 65fc27b2，是既有部署事实，本轮未改动。
