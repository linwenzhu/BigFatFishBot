# VERA 写作模型选择

## 使用

在管理台「每日文学创作」选择账号和日期，在「本次生成模型」选择 Kimi K3.1 Pro 或 Mistral Large 4。确认框显示模型、素材截止时间、预留费用和写作 Skill 版本。两个入口使用完整写作 Skill 1.1.0，同一账号和日期仍只接受一次生成。

Kimi 作为默认配置及自动创作模型。Mistral 通过 AIHubMix 处理手动任务。所属微信或 QQ 账号先发 `/daily-writing model mistral`，阅读数据用途，再按提示发确认命令。撤回使用 `/daily-writing model mistral off`。写作、手动投递、自动投递和后台读稿继续分别授权。

生成任务保存所选配置和授权版本。发送请求前重新核实用户、素材、人物版本、配置和授权。两个供应商共用原有单篇、单用户、每日和系统预算。Mistral 将 USD 价格按每美元 8 元换算为 CNY 预算单位，最终账单在 AIHubMix 查看。服务端使用低推理、总输出上限 4,096 Token 及可见回复的校验，优先核实网关实际计费模型标头。单次请求无客户端重试。模型名映射、回退和结构修复应在 AIHubMix 的写作凭证设置中保持关闭。[模型与费率](https://aihubmix.com/model/mistral-large-4-0) · [网关身份与回退说明](https://docs.aihubmix.com/en/api/Model-Mapping-Fallback)

## 验证

- 写作专项验证了 QQ 和 iLink 手动选择、两个模型加载相同的新版 Skill、确认接口冻结选项、撤权拦截、网关模型响应及单次 POST。
- QQ 和 iLink 分别使用合成 SQLite 数据库演练了当前生产源码、候选源码、当前生产源码的顺序切换。两次完整性检查和外键检查均通过。
- TypeScript、Vite、Ruff 和格式检查通过。Safari 在独立候选 Core 上验证了 Skill 版本、模型选择器和纯文本预览。Chromium 受本机会话的 Mach 端口权限限制。
- 实际运行的 Core 是 `547e440a`，本机生产预检通过。当前会话写入生产 releases 目录返回 `PermissionError 1`，切换前即停止。生产重启、文章生成、投递及额外真实模型请求均为零。

## 部署与回退

部署时先确认运行中的 Core release、两个数据目录、两套私有模型配置及管理台工件。发布脚本通过在线 SQLite 备份保存两份独立备份，然后替换 Core。QQ 和 iLink 适配器继续通过同一地址连接。脚本核对两渠道状态、聊天模型及 Runtime、原创作设置和两个模型的配置状态，失败时恢复原 Core。旧版可打开启用加法迁移的新库，发布之前的旧程序会因快照差异跳过尚未发出的 Mistral 任务。已有用户与模型的授权以各库实际状态为准。

在可写生产目录且能使用当前用户 LaunchAgent 的 Mac 会话，从版本库根目录运行以下命令。部署以本机已构建的 `web/dist` 和已经提交的源码为输入。

```sh
PYTHONPATH="$PWD/src" .venv/bin/python scripts/deploy-writing-model-choice.py
PYTHONPATH="$PWD/src" .venv/bin/python scripts/deploy-writing-model-choice.py --apply
```

发布检查仅访问本机管理 API 并校验私有模型配置。真实付费创作由有授权的账号日后从管理台发起。
