# VERA W4 验收

参照 [W4 任务书](../tasks/W4-vera-daily-writing-production-and-manual-push.md)。既有完整 D bundle 用于全部文学创作。真实模型请求、真实发信和生产写操作均为 **0**。

| 阶段 | 验证结果 |
| --- | --- |
| W401 | 国际区和中国区经 HTTP Mock 校验，含 307、429、超时、一次出站和不完整计量。合成账本证明 80 微元只按合成换算计入 12 微美元系统费用。真实连接、费用与响应待单独验收。 |
| W402 | Fake SDK 与 ASGI 覆盖合法新入站、无凭据等待、错 bot、旧回放、会话失效、续期补发、撤回以及 QQ 未知回执和分片恢复。平台窗口、限额与收件待验。 |
| W403 | 管理面多次确认、日期选择、31 轮已归档素材、今日 cutoff、29 天历史、未来拒绝和同日复用。迟到聊天未进入冻结快照。 |
| W404 | 两用户运营激活独立，关闭自动后仍可手动生成或推送。老订阅默认未激活。 |
| W405 | 保留期限按本人确认延长，期限与撤回清理可验证。历史状态使用可追溯证据。未穷举所有时区边界和时钟跳变交错。 |
| W406 | 验证同源会话、权限、预检、分项读稿、费用及状态。已添加真实后端日期、激活、纯文本和窄屏 Playwright 用例。浏览器断言受当前隔离环境阻塞。 |
| W407 | 同日关闭和遗忘后重新开通不能再次调用。旧程序实际读取升级后的文章、回执及聊天，遗忘后再升级未复活这些资料。 |
| W408 | 以本节日志结果为准。真实浏览器和实际 Native 实例需要可用的隔离环境。 |
| W409 | D16 基线固定在 4368b9af2273a9b47f00ca325c76e99db18c2ad0。D16 排空增加在途写作和投递检测。 |

| 验证 | 实际结果 |
| --- | --- |
| 开发线全量 Python | 584 通过、4 跳过、10 失败，退出 1 |
| D16 集成全量 Python | 598 通过、6 跳过、10 失败，退出 1 |
| 同环境 D16 基线 | 536 通过、6 跳过、10 失败，退出 1 |
| 专项、实际降级及旧人格合并 | 37 通过，退出 0 |
| Pi Worker | TypeScript 通过、20 通过 |
| 静态检查和前端 | Ruff lint/format、Vue typecheck、Vite 通过 |
| Chromium | 后端执行应用 startup 后监听 127.0.0.1:18734 被拒，后端退出 3、Playwright 退出 1。单独启动本机 Chromium 的 Mach port 注册也被拒，未执行浏览器断言 |

集成与 D16 基线的 10 个失败节点完全相同，均涉及本地端口。实际命令使用 PYTHONPATH=src python -m pytest -q、ruff check .、ruff format --check .、npm --prefix web run typecheck、npm --prefix web run build、npm --prefix web run test、Pi Worker typecheck 与 test。回滚测试设置 BFF_PRE_DAILY_WRITING_SRC 和 BFF_W3_SRC 指向实际旧 Git 树。

## 固定工件和上线条件

从本机集成 Git 快照 2fcd022dff78851954fa192c3e5c072fcf28b96c 离线构建只读候选，使用锁定 Python 与 npm 依赖。文件位于 maintenance/vera-w4-candidate-2fcd022/app。512 项 manifest 全部通过校验，SHA-256 为 de2c8a06f0fccc6e9203c6256cee60c23510f8e9346abda4ad6e2ff70aef4e61。工件记录本机源码及构建工具提交，GitHub 对应提交的标识因创建方式而异。

原部署工件元数据是 d4c82c468ba6fc112ea676eb4995d845bd3496f1，共享 Runtime 选择文件为 Pi。DeepSeek 来自原部署验收记录，当前权限无法独立核实在线进程。正式开通仍需发布授权、真实人民币费率与独立预算、本人分项授权、可访问的 Chromium/Native 隔离后端及实际手机收件。W1 文学质量尚未实测。
