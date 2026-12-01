# D10 · Web 管理后台验收

本机使用 Vite 锁定构建、Vue 3、Element Plus、TypeScript、FastAPI 和合成 SQLite。管理端与渠道 API 同源，默认绑定本机环回。构建和浏览器测试用真实 FastAPI 接口，页面统计读取 SQLite。

- 后端验证未登录或只持渠道 Token 被拒、跨来源拒绝、HttpOnly 会话及 SameSite、CSRF、二次确认防重放、脱敏身份及审计。管理员批准不写入用户同意。
- Chromium 实际验证错误凭证提示、登录、运行总览、审批确认、审计、人格版本、费用页、后端异常提示和退出。截图采用合成用户与真实本地运行结果。
- 管理页提供用户筛选及审批、封禁、人格授权和撤销，提供人格启停、配置热加载和已暂存版本回滚，任务表查看批次、尝试、回执及取消未领取任务。
- 费用按今日、近 7 天、近 30 天显示估算和联网预留。P50/P95 窗口只含当前 Core 的样本。支持有可核验用户记录的费用拆分和渠道汇总，旧数据来源不可确认时归为「未标记」。逐人格账单及上游对账仍待实现。版本页显示已校验的旧版，回滚仍由管理员先在服务端暂存再发起。任务失败原因的细粒度归因仍待完善。

## 启动、构建与接口

```sh
npm --prefix web ci
npm --prefix web run typecheck
npm --prefix web run build
npm --prefix web exec playwright install --only-shell chromium
npm --prefix web test
```

启动 V2 Core 时设置独立的 `BFF_V2_ADMIN_KEY`（至少 40 个 ASCII 字母数字），在已有命令加 `--admin-dist /absolute/path/web/dist`。在本机打开 `http://127.0.0.1:8810/admin/`。管理 API 位于 `/v2/admin`。使用 `POST /login`、`GET /session`、`POST /logout` 管理会话，读取 `/overview`、`/users`、`/personas`、`/personas/{id}/versions`、`/tasks`、`/usage`、`/events`。写入先 `POST /confirmation` 获取一次性确认，再 `POST /operations` 提交同一操作，且设置同源和 CSRF。

[运行总览截图](assets/qq-admin-overview.png) · [安全设计](../design/D10-admin-web.md)
