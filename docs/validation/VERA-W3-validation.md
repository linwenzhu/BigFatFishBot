# VERA 每日文学创作 W3 验收

| 任务 | 验证结果 |
| --- | --- |
| W301 | Fake clock 验证跨自然日、重复扫描、DST 23/25 小时、手动与排程的唯一任务。重复启用和取消中的请求有持久化恢复边界。Core 使用同一后台循环，关闭开关时不领取生成任务。 |
| W302 | 带渠道令牌的真实 ASGI 验证 QQ 领取、账号错配、双重 claim/authorize、重复 receipt、主动停用、明确拒绝、断线及 unknown。多片测试保存确认前缀，重启后不重发未知片或发送其后缀。OneBot 真机主动投递待获批。iLink 主动发送接口返回不可用，本人可通过正常回复路径获取作品。 |
| W303 | ASGI 验证管理会话、同源 CSRF、版本冲突、配置回读、账号脱敏及一次性确认。后台只有运营元数据，文集经所属账号和渠道读取。Vue 类型检查和 Vite 构建通过。真实后端的 Chromium 配置与窄屏用例已添加，端口拒绝发生在浏览器测试运行前。 |
| W304 | 完成 Fake Provider、模拟回复、ASGI 渠道与控制台、实际旧源迁移回滚、Pi Worker 和两组全量回归。对照见下表。 |
| W305 | 独立候选分批提交，含[架构](../design/VERA-W2-W3-integration.md)、[W2 验收](VERA-W2-validation.md)和[部署回滚说明](../deployment/VERA-daily-writing-runbook.md)。 |

## 测试命令与结果

| 项目 | 命令 | 结果 |
| --- | --- | --- |
| W2/W3 专项与旧人格合并 | `pytest -q tests/test_daily_writing_runtime.py tests/test_daily_writing_migration.py tests/test_unified_personas.py` | 26 通过，退出 0 |
| 锁定的 Pi Worker | `npm --prefix runtimes/pi ci --offline --ignore-scripts`，`npm --prefix runtimes/pi run typecheck`，`npm --prefix runtimes/pi test` | 20 通过，退出 0。TypeScript 通过 |
| 候选 Python 全量 | `pytest -q`，迁移测试使用实际旧源码，Pi 依赖已离线补齐 | 573 通过、4 跳过、10 失败，退出 1 |
| 基线 Python 全量 | 同 Python 环境与 Pi 依赖，独立源码快照运行 `pytest -q` | 552 通过、4 跳过、10 失败，退出 1 |
| Python 静态检查 | `ruff check .`、`ruff format --check .` | 通过，退出 0 |
| Web | `npm --prefix web run typecheck`、`npm --prefix web run build` | 通过，退出 0 |
| Chromium | `npm --prefix web run test` | 退出 1。隔离后端监听 `127.0.0.1:18734` 被拒，后端退出 3，浏览器断言未执行 |

两个全量失败集合相同。失败属于原有需要本机监听端口的 D13 Core、进程中断回执、OneBot 测试网关和 WeCom 测试，诊断为 `PermissionError: [Errno 1] Operation not permitted`。最初因 Pi 依赖物缺失还有 21 项失败，离线安装锁定依赖后通过。新增 Chromium 用例要在允许本机监听的隔离环境重验。浏览器窄屏和 XSS 渲染没有取得运行证据，控制台避免输出作品正文并经 ASGI 校验权限。

本轮真实模型请求 **0**、真实渠道发送 **0**，文学质量未实测。GitHub 候选只用于独立审查。生产前需合并审查后的 D16 基线、复验本机浏览器、单独批准及验证实际 Kimi profile、配额、QQ 手机收件和真实授权。iLink 主动投递另取平台能力证据。
