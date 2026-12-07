# D17 DSH 前置盘点与管理台/发布准备

执行角色：DSH。范围：只读生产盘点、管理台测试方案、发布准备。**未执行 S06/S08/S09 的实际改动，未修改核心模块、生产、权威数据库或未审查代码。**

## 1. 基线与实际生产差异

| 项目 | D17 任务书基线 | 本机实际 |
|---|---|---|
| 集成分支 | `c9511feb8157a0568dacadee6c3bd5e5c2c5f194` | `origin/dsh/vera-daily-writing-integration` @ `f1330bd` |
| D17 任务书 | `9286c1b13ac17e3db31c124299444db7c8f2398b` | 同 |
| 实际生产 release | 报告为 `547e440a` | **`450ed00b`**（`450ed00b69deb935bbc55888e919be9224a9dbb6`） |
| main | `39f388bb3c297e35e3b15c5b0f5eee61f6b23055` | `c99c895`（本地 main；需审查远端一致性） |
| D16 | `1e1104d2337bbc4d3c2d8af2e9df6962dfb8329b` | `1e1104d2` |
| 生产 manifest SHA-256 | 未给出 | `12af04b37491b6c53527bab0b938413cbfdec3353531ebc3ffbe983f16c42e39` |
| W5 写作 Skill | D17 要求 W5 保持隔离 | 生产已包含 **1.1.0**，且管理台可选 Kimi/Mistral |
| Mistral | D17 要求实验隔离 | 生产已有 manual-only `mistral-large-4` profile |

这是 D17 前必须由作者/审查确认的基线差异：生产已经包含 W5-P 内容，而 D17 任务书要求 W5 不混入。**DSH 不擅自回滚或切换。**

分支祖先关系（只读核对）：

- `origin/codex/vera-w5-literary-pilot` @ `38d9a88`
- D17 文档 @ `9286c1b`
- 与集成分支共同祖先 `c9511fe`
- 生产源码 `450ed00b` 由 W5-P 生产分支（含 `f1330bd`、W5 合并与 model-choice）构建，不是 D17 任务书报告的 `547e440a`

## 2. 生产只读盘点（未改动）

```text
Core：running，release 450ed00b
DB schema user_version：QQ=11，iLink=11
QQ users=3，turns=62，dw_material=374，dw_articles=2，dw_jobs=2，dw_usage=3，dw_provider_grants=1
iLink users=3，turns=37，dw_material=2，dw_articles=1，dw_jobs=1，dw_usage=0，dw_provider_grants=0
```

配置只读核对：

- 写作 Skill `1.1.0`；模型 profiles：`kimi`、`kimi-cn`、`mistral-large-4`（manual-only）
- 单篇/单用户/每日预算 **5 CNY**，每日请求 3；自动任务关闭；投递开启
- 普通聊天仍为 DeepSeek + Pi；Runtime active/effective=pi
- iLink online、backlog 0；QQ 适配器当前离线，LLBot 登录签名失效，属 QQ 登录态问题
- 未读取/输出聊天正文、凭证、原始身份或私钥

## 3. 管理台 S06 测试方案（待 Codex 接口冻结后执行）

现有入口：`web/src/main.ts`、`web/src/DailyWritingPanel.vue`、`web/e2e/admin.spec.ts`。测试使用隔离 Core + 合成双库 + 假模型，不连生产、不发真实消息、不产生费用。

### A. 组件与运行错误

- 启动隔离 Core，浏览器打开 `/admin/`
- 监听 `console.error` 与 Playwright `pageerror`
- 覆盖：登录、深链、刷新、渠道勾选（QQ/iLink）、`el-switch` 保存/重载、日期列表
- 断言无 unknown component、无 Vue warning、无 404 chunk、无未捕获异常
- 若发现 `ElCheckboxGroup`/`ElSwitch` 等缺失，记录并等 Codex UI 接口冻结后统一修，不先改核心

### B. 每日创作 UI

- 日期预检：不同天数/素材数，展示实际选用数、总数、partial、版本、时间窗
- 保守报价：Kimi/Mistral、CNY/USD、输入/输出/缓存费率、剩余预算，确认只读不创建请求
- 阻塞原因：无素材、无授权、上下文超限、预算不足、已有作品/已发送/unknown、模型不可用
- 可执行动作：未出站可恢复失败重新预检；已生成/已发送不重复生成；未知不重发
- 模型选择：默认 Kimi，Mistral 需独立授权，切换后报价和 Skill 版本一致
- 权限与运营开关分离：授权记录只读，手动投递与自动总开关独立，账号隔离
- 错误显示：稳定 reason_code、可执行下一步、不显示原始异常/上游 message/正文

### C. Runtime/运营面板

- 显示 configured/available/effective/actual path、Worker 状态、样本/时间窗、P50/P95、预留/已知费用、回退原因
- 不以 Ready 等同 Pi 实际使用
- 管理认证：错误凭证、限流、CSRF、非本机、旧会话/旧 key 语义（按 Codex 冻结接口）
- 所有断言基于合成 fixture；不执行真实付费、不真实推送

### D. 执行命令草案（待接口冻结）

```sh
# 隔离 Core + 合成库；不指向生产 state
cd web
pnpm exec playwright test e2e/admin.spec.ts --project=chromium
pnpm run build
npx vue-tsc --noEmit
```

当前本机 Chromium 受 Mach 端口权限限制；Safari 可作补充。失败必须记录 nodeid/退出码，不把环境失败算通过。

## 4. S08 发布准备（只准备）

### 候选与版本

- 基于 ChatGPT 审查通过的 Codex D17 SHA 建 `dsh/d17-release`
- 只合并已审查提交；不合 main、不 force-push、不 cherry-pick 未审核补丁
- 记录 main/D16/集成/W5/D17 精确 SHA、merge-base、artifact manifest、配置版本、DB schema
- 生产 artifact 排除研究/维护/验收脚本、真实聊天、凭证、备份、私有数据

### CI 门禁

- Python 全量与 D17 专项、Ruff/format、Python 类型检查适用范围
- Pi TypeScript/worker 构建与测试
- Vue typecheck/build
- 隔离 Playwright（Chromium/Safari 记录真实结果）
- 迁移/回滚（隔离备份）、secret/log safety、依赖锁与可重复构建
- 每次失败记录命令、退出码、nodeid、与基线比较；skip/环境失败不计 pass

### 切换与回滚

- 只读核对唯一 Core 写者、两权威库路径、健康、当前 release、manifest、配置
- 切换前双库一致备份；排空任务/发送队列；失败恢复旧 Core
- 不直接在线改代码、不手工 patch venv、不清除失败/unknown 账本
- 真实生产切换待用户最终确认；本轮不执行

## 5. S09 全链路验收（待执行）

待 Codex 核心审查通过、S06/S08/S09 获准后，用同一候选 SHA/artifact 在隔离双库执行：聊天→采集→归档→历史补录→日期预检→预算预留→fake 文章→管理端阅读→fake outbox→回执→撤权/forget；覆盖 Pi 路由/回退、重启、失败/unknown、冷却、多分片、浏览器。最终提交 `docs/validation/D17-reliability-audit.md`。

## 6. 当前阻塞

1. 生产已含 W5-P/model-choice，与 D17 “W5 隔离”基线冲突，需要作者/审查决定 D17 基线。
2. Codex D17 核心提交尚未审查，S06/S08/S09 不启动。
3. QQ 当前离线（LLBot 登录签名失效），需要重新登录；不影响只读盘点。
4. 本机 Chromium 端口权限限制，Playwright 完整浏览器需可用会话或 Safari 补充。
