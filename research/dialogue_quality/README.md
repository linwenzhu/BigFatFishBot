# D11 对话实验

合成案例及研究脚本独立于运行程序。不要以真实账户、线上环境变量或生产数据库启动这些命令。

## 固定材料和现有链路

在项目根目录运行。

```sh
uv run python -m research.dialogue_quality.run cards --output-dir /tmp/d11-cards
uv run python -m research.dialogue_quality.run capture --output /tmp/d11-screening.json
uv run python -m research.dialogue_quality.run capture --director-off --output /tmp/d11-no-director.json
```

不同案例使用独立作用域，SQLite 在内存中。模型 MockTransport 仅接收 `d11.invalid` 的 Chat Completions 请求。回放输出包含经过实际 SDK 组装的合成 Prompt、固定替身回复、分层估算、分段预览和落库正文。输出目录保留在本机。

## 上游原生检查

- 在 [R11 固定版本](../../docs/research/R11-upstream-runtime-analysis.md) 检出上游。依赖、程序和运行目录置于项目之外。
- SparkCore 在 `apps/web` 安装仓库锁定依赖。复制 `adapters/sparkcore-native.ts` 到实验副本的应用根目录，运行 `node --import tsx d11-native.ts /绝对路径/到/datasets/screening.json`。12 条 JSONL 为上游实际意图及表达姿态，并含提示片段。
- MaiBot 使用 `maibot init` 创建每个人格的隔离目录。将转换出的 `personality`、`chat.reply_style.private_chat_prompts` 写入各自本地配置。禁用遥测、记忆、表达学习和渠道后，在模型目录建立单一 OpenAI 提供商 `http://127.0.0.1:18744/v1`，模型固定 `deepseek-flash`，Planner、Replyer、Utils 使用此模型。运行 `uv run python -m research.dialogue_quality.adapters.model_stub --output /tmp/d11-mai-wire.jsonl`，通过 MaiBot 原生终端输入筛查样本。脚本捕获非流式和 SSE 工具请求。避免将模型桩暴露给其他进程或账户。
- SillyTavern 使用隔离数据目录在回环地址启动，给两个案例分别新建浏览器上下文。以安装 Playwright 的解释器执行 `python -m research.dialogue_quality.adapters.sillytavern_native --chromium /路径/到/chromium --cards /tmp/d11-cards --output /tmp/d11-st-wire.json`。脚本导入 v2 卡、调用原生前端组装和模型请求，并用浏览器拦截取代真实模型。卡片/用户历史断言可检测从提示词中省略角色或对话的情况。

## 正式盲评

付费执行需要单独预算授权和四组同条件验证。收集 `case_id`、`engine`、`reply`、`status`，每组与每个案例恰好一条记录。实际模型响应标为 `real_model`，固定替身及失败不能进入盲评。

```sh
uv run python -m research.dialogue_quality.ratings blind --set screening --seed 11 \
  --input /tmp/d11-paid.json --output /tmp/d11-blind.json --key /tmp/d11-private-key.json
uv run python -m research.dialogue_quality.ratings score --baseline legacy \
  --key /tmp/d11-private-key.json --ratings /tmp/d11-human-scores.json --output /tmp/d11-scores.json
```

评分文件以匿名回复编号索引，每项含六维 `scores` 及严重失误、机械回复、重复、漂移、虚构或隔离错误等 `flags`。引擎映射只在评分完成后使用。社交上下文、回复原始文本及不同引擎的实际送达结果分别记录。

## 第二轮真实模型

`python -m research.dialogue_quality.experiment --matrix` 显示四组槽位和费用上限。真实模式仅接受已批准的独立预算，监听本机回环，用实验专用 `BFF_D11_LAB_TOKEN` 鉴权。上游密钥从 `BFF_D11_EXPERIMENT_API_KEY` 获取，单独 SQLite 台账记录预留、用量和费用，失败或缺少用量时保留对应预留。重启使用同一本台账。 `--approved-ablations` 仅在额外消融获批准后使用。

Legacy 和 SparkCore Strategy Hybrid 使用 `run capture --relay`。后者另传 `--spark-packets`，只增加实际 SparkCore 策略段。SillyTavern 使用 `sillytavern_native --relay --all`，对照使用 `--full-card`。MaiBot 用固定版虚拟环境执行 `research.dialogue_quality.adapters.maibot_native`，传入隔离根目录、上游程序及转换卡。VERA 完整对照须在导出时显式传入 `--vera-peer lin_zhaowan`。

盲评由 `round2_report --directory DIR --replayed` 生成。保存独立映射，人工评分完成后以 `--ratings FILE` 读取每位评分者的结果。同一份真实回复的分段复核使用 `experiment --delivery-replay`，该模式需要单独本地台账并复用真实响应，不出网。 [实测记录](../../docs/validation/D11-dialogue-round2.md)

## 简版盲评与后续矩阵

`blind_review --source PRIVATE_ROUND2 --output PAGE --key PRIVATE_KEY` 从第二轮归档生成独立 HTML。归档保留原始和完整分段回复。页面提供单选、平局、进度与可选详细评分。保存并封存同份匿名映射，避免中途重新洗牌。评分导出后用 `review_analyze --key PRIVATE_KEY --review EXPORTED_JSON --output STATS` 汇总。采用多个 `--review` 可统计评价者分歧。各轮数据独立，源响应及真实评价文件保留在本机。

使用 `study_budget plan` 查看下一轮固定费用上限，见 [留出和长对话计划](../../docs/validation/D11-holdout-and-long.md)。经独立批准并登记后，付费出口使用 `--approved-live --study-id` 打开现有实验钱包。离线桩和严格重放用单独的 `--ledger`；不能使用试运行或生产钱包。未来留出结果以 `legacy.json` 与候选文件归档，SillyTavern 使用 JSON，MaiBot 使用 JSONL。用 `blind_review --holdout-candidate` 生成双选页，失败位置保留。

## 第四轮正式候选

`sillytavern_smoke` 使用上游固定版本进行多作用域、双人格原生编译检查。真实付费矩阵通过 `round4_run` 执行。第一批 Legacy 与候选各 44 项分组封存；只补跑候选时，`--legacy-from` 需附独立授权，生成三本新台账，原始证据不覆盖。

`aggregate_review prepare` 根据三个队列的实际结果生成匿名 JSON 和独立映射。工作簿通过 `review_workbook.mjs` 读取匿名 JSON 生成，使用桌面工作区提供的 Artifact Tool Node 环境。保存填好的表后，运行 `aggregate_review score --workbook ... --key ... --output ...`。只将程序及汇总纳入仓库，私有回答、参数追踪和匿名映射不提交。 [综合评分规范](../../docs/validation/D11-dialogue-round4.md)
