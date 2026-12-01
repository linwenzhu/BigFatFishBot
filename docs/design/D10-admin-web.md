# D10 · Web 管理后台设计候选

Vue 3、TypeScript、Vite、Vue Router 和 Element Plus。发布产物静态资源与 FastAPI 同源，独立管理监听固定环回。采用现有 Core、Store 和 PersonaManager 执行业务。

## 认证与会话

管理凭证单独生成和分发，使用强随机引导密钥创建登录会话。管理、渠道、OneBot 三类凭证互不通用。生产候选会话采用服务端保存摘要、不透明随机 ID、HttpOnly、SameSite=Strict、按部署 HTTPS 设置 Secure。登录全局及来源双重限速，失败不区分账号存在。状态变更必须校验准确 Origin、会话和 CSRF 一次性或会话绑定令牌。禁止将口令、会话密钥、正文、原始 ID 写入日志。开发阶段只读概览可以用独立强随机 Bearer 放在当前浏览器内存，请求仅向同源，刷新即需重新登录。

## API 与数据边界

| 路由资源 | 权限与约束 |
| --- | --- |
| overview、model usage、tool usage、events | 只读聚合与 allowlist。区分实际调用、SQLite 估算与上游账单；真实性缺少指标时展示「暂无数据」。 |
| users、persona registrations | 以短期脱敏标识选择用户，消息正文及长期记忆正文无接口。渠道只有经过验证的来源字段才能筛选。 |
| user approval、block、unblock、persona grants | 共享现有管理业务逻辑，禁止修改用户隐私同意。封禁及撤销需要二次确认并记录操作者、时间、对象伪名和结果。 |
| persona reload、version rollback | 仅从服务端指定目录加载，沿用校验和回滚。API 不接收路径、完整提示词或作者剧情文件。 |
| task inspection、cancel | 依赖 D08 的持久状态、租约和取消语义。UNKNOWN 不提供无条件重发。 |
| memory、quality | 返回统计、类别及处理状态。内容查看和导出属于独立授权议题。 |

## 初版边界及验收

作者已批准管理写入边界。初版实现本机独立候选登录、脱敏概览、审批及人格写入、未领取任务取消和审计。线上安装需生产切换批准。端到端覆盖未认证拒绝、伪造来源拒绝、错误处理、空状态与真实聚合。后续测试会话、二次确认、并发安全、账号和密钥脱敏、未知发送结果禁止自动重发。
