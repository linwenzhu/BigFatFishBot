# VERA W4 生产部署报告

执行时间：2026-12-07 01:10–01:30（Asia/Shanghai）。用户已批准生产部署；真实写作、真实文章发送和每日自动推送均未开启。普通聊天保持 DeepSeek + Pi。

## 结论

- 生产已切换到 W4 固定候选 `65fc27b2a93fc550ccc7bd402dddb4b8916f1725`，独立 release：`~/Library/Application Support/BigFatFishBot-D16/releases/65fc27b2`。
- Core/QQ/iLink 均为唯一 W4 消费者；两渠道在线、backlog=0；`/v2/admin/models active=deepseek`，`/v2/admin/runtime active=pi/effective=pi/fallback=false`。
- Daily Writing：`approved=false`、模块/采集/自动/投递全关、预算与请求上限 0、usage/total/entries 均为 0；管理端页面与 API 可访问，手动入口受批准与预算门槛保护。
- 真实外部模型调用：0；真实文章生成/发送：0；自动推送：0。
- Kimi 中国区 Key 复用：configured（未输出、未上传、未写 Git）。

## P01 上线前门槛

现场：D16 `d4c82c4` release、DeepSeek、Pi、8810、D11 权威库，已补 `sillytavern` extra。发现并修复两处发布缺陷：

1. `web/src/main.ts` 未注册 `ElSwitch`，每日创作页开关不渲染，两条 Playwright 失败 → 修复（`5adb794`）。
2. `model_provider.py` 对独立 `DAILY_WRITING_PROFILES_FILE` 的 profile 未设置 `key_configured`，写作模型永远 `model_not_configured` → 修复（`65fc27b2`）。

固定候选：`maintenance/vera-w4-candidate-65fc27b2/app`，515 项 manifest 全部 OK，`MANIFEST.sha256` SHA-256 `1d1c097f09d87c1bda2d89769612ee55aed633d42b9f8b41cb66e14f8f2adef8`；Playwright 1.58.0，Chromium 真实启动成功。

```text
全量 Python（清理代理环境）：606 passed, 8 skipped, 0 failed
W4 专项/迁移/旧版回滚：62 passed（BFF_PRE_DAILY_WRITING_SRC=/tmp/w4-pre/src, BFF_W3_SRC=/tmp/w4-w3/src）
真实 Native + Fake Provider：3 passed（ST 1.19.1/18755 + Chromium）
Playwright 每日创作二例：2 passed（真实后端 18734）
其余管理台 Playwright：7 passed；整份 spec 串跑时两条登录点击超时，单独运行通过（已记录为测试顺序/资源回收抖动，不冒充整份全绿）
Ruff lint/format、Vue typecheck、Vite build：passed
Pi Worker：20 passed、tsc passed
```

隔离迁移演练（权威库一致备份）：两份库升级到 schema 11、integrity ok、fk 空；`dw_config` 默认关闭；聊天/回执计数保留；自动生成 `pre-daily-writing-*.sqlite3`；旧 D16 源码可读取升级后库（QQ chats 48/outbound 752、iLink 37/92）。未在生产直接试迁移。

## P02 Kimi 凭证复用

- 来源：本机 D14 `core.env` 的 `KIMI_API_KEY`；未输出、未写 Git。写入私有引用文件 `~/Library/Application Support/BigFatFishBot-D16/writing/kimi-cn.key`（0600，目录 0700），仅此一份引用。
- 独立 profile `~/.../writing/daily-writing-profiles.json`（0600）：`provider=moonshot-cn`、`adapter=kimi`、`base_url=https://api.moonshot.cn/v1`、`model=kimi-k3.1-pro`、JSON mode、low reasoning、768 reserve、`max_tokens`、无工具/无重试。
- 人民币四项费率：输入 13 / 输出 68 / 缓存命中 1.3 / 缓存写入 13 CNY 每百万 Token（官方定价页；未命中缓存与缓存写入同价）。离线 `WritingProvider.verify` 通过，管理端显示 CNY 与对应费率。
- FX 准备：0.16 USD/CNY（保守上限），有效期至 2027-01-01，basis `conservative-0.16-usd-per-cny`；未获写作费用授权，因此 `DAILY_WRITING_PRODUCTION_APPROVED=false`，真实请求上限 0。
- 未发任何 Kimi 请求；key 当前有效性/余额标记 `unverified`（离线不能证明）。

## P03 生产切换

1. 记录旧服务：D16 labels `com.bigfatfishbot.d16.{core,qq,ilink}`；停前 QQ/iLink pending/undelivered/uncommitted=0，writing 表尚不存在。
2. 停 D16 适配器（首次 drain 命令因 shell 变量未导出未生效，已显式 bootout 并确认 0 进程，未继续到 Core 外的错误状态）→ 停 D16 Core，端口释放。
3. 最终备份（SQLite backup API、无 WAL、0600）：
   `~/Library/Application Support/BigFatFishBot-D16/backups/65fc27b2/final-20261207-012407/`
   QQ schema 11 users2/turns48/inbound309/outbound752；iLink users3/turns37/inbound41/outbound92；integrity ok。
4. 安装 W4 release，复制 D16 staging 的 core/qq/ilink env、D11 权威 dual、账号绑定与模型/Runtime 选择；新增关闭态写作配置。
5. 启动 W4 Core：health 200（PID 41457）；启动适配器：QQ 41610、iLink 41614；`ilink_poll_connected` owner/friend1/friend2。触发 runtime 校验后 Pi Worker ready（QQ 42802 / iLink 42801，SDK 1.8.0，validated=true）。
6. 管理端：`daily-writing approved=false`，enabled/capture/auto/delivery=false，profile kimi-cn/CNY，usage 0。
7. `/v2/admin/overview`：QQ online=true/accounts=1，iLink online=true/accounts=3，backlog=0，version=65fc27b2。

## P04 回滚与验收

- 一级：管理端关闭创作与投递，`DAILY_WRITING_PRODUCTION_APPROVED=false` 重启 Core；不产生写作出站。
- 二级：`launchctl bootout` W4 三个 label，恢复 D16 `com.bigfatfishbot.d16.*` plists；保留最新权威库，不用旧备份覆盖新聊天/回执。回滚前按 runbook 执行 dw 关闭/清理事务；旧 D16 已实测可读升级库。
- 普通聊天手机复测、首次真实 Kimi 创作、friend1 实际发送仍需用户参与；本次未虚构发送。

## P05 剩余阻塞

- 手机普通聊天复测（QQ/微信各一条合成消息）与 Pi 实际任务验收待用户。
- 写作费用/人民币预算、逐用户模型与投递授权未批准；真实创作 0。
- 自动推送默认关闭，保持关闭。
- 整份 Playwright spec 串跑的两条登录超时需后续测试隔离修复（单例通过）。

## 创作开通（2026-12-07 01:35，用户授权 1 元）

- 私有 core.env：`DAILY_WRITING_PRODUCTION_APPROVED=true`、`GLOBAL_DAILY_COST_MICROS=1000000`，修正 `PI_WORKER_SCRIPT` 指向 W4 release；重启 W4 Core。
- 管理端配置：`enabled=true`，`currency=CNY`，`profile=kimi-cn`，预算 `per_article=per_user=daily_budget=1,000,000`（1 元人民币微单位），`daily_requests=2`；`capture/auto/delivery` 仍关闭。
- 模型：`kimi-cn`、`https://api.moonshot.cn/v1`、`kimi-k3.1-pro`、CNY 13/68/1.3/13 每百万 Token；FX 0.16 USD/CNY。
- 开通后状态：QQ online/accounts=1、iLink online/accounts=3、backlog=0；`active=pi/effective=pi`；今日 usage 0 次/0 micros，真实创作与发送均为 0。
- 自动推送、采集、投递保持关闭；真实创作用户仍可在管理端手动发起。
