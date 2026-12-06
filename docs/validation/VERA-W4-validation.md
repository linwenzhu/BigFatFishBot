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
| W409 | D16 基线更新为 1e1104d2337bbc4d3c2d8af2e9df6962dfb8329b。纳入 SillyTavern 运行依赖热修及在途写作、投递排空检查。 |

| 验证 | 实际结果 |
| --- | --- |
| 开发线全量 Python | 584 通过、4 跳过、10 失败，退出 1 |
| D16 集成全量 Python | 598 通过、6 跳过、10 失败，退出 1 |
| 同环境 D16 热修基线串行复测 | 536 通过、6 跳过、10 失败，退出 1 |
| 专项、实际降级及旧人格合并 | 37 通过，退出 0 |
| Pi Worker | TypeScript 通过、20 通过 |
| 静态检查和前端 | Ruff lint/format、Vue typecheck、Vite 通过 |
| Chromium | 后端执行应用 startup 后监听 127.0.0.1:18734 被拒，后端退出 3、Playwright 退出 1。单独启动本机 Chromium 的 Mach port 注册也被拒，未执行浏览器断言 |

集成与 D16 基线串行复测的 10 个失败节点完全相同，均涉及本地端口。基线首次并行运行还出现一次既有 Kimi 切换测试等待任务超时，535 通过、6 跳过、11 失败。该项在串行复测通过。实际命令使用 PYTHONPATH=src python -m pytest -q、ruff check .、ruff format --check .、npm --prefix web run typecheck、npm --prefix web run build、npm --prefix web run test、Pi Worker typecheck 与 test。回滚测试设置 BFF_PRE_DAILY_WRITING_SRC 和 BFF_W3_SRC 指向实际旧 Git 树。

## 固定工件和上线条件

从本机集成 Git 快照 17570c8e956effed4cf2f0ca21c06aee8f2f24ad 离线构建只读候选，使用锁定 Python 与 npm 依赖。文件位于 maintenance/vera-w4-candidate-17570c8/app。514 项 manifest 全部通过校验，SHA-256 为 79448df88fb61ab8c8f0ce93f68ed49b34b1c6704bc77f9d5300ddb7c4146107。工件导入了固定的 Playwright 1.58.0，工件自身的专项回归再次 37 通过。GitHub 对应的工件源码树为 [4c88693f6cb6](https://github.com/linwenzhu/BigFatFishBot/commit/4c88693f6cb68e7e0df66f39e6d55bb481ac097c)，与本机封存源码树一致。

原部署工件元数据是 d4c82c468ba6fc112ea676eb4995d845bd3496f1，共享 Runtime 选择文件为 Pi。DeepSeek 来自原部署验收记录，当前权限无法独立核实在线进程。正式开通仍需发布授权、真实人民币费率与独立预算、本人分项授权、可访问的 Chromium/Native 隔离后端及实际手机收件。W1 文学质量尚未实测。
