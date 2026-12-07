# VERA W8 发布候选准备（P4/W807）

## 候选

- 分支：`dsh/vera-w8-release`
- 核心基线：`3b88cdb57b740222a89f8cd785c65474a2e602ce`
- 管理台提交：`ce288fcf2edf75d6cbfec27a80da735ffb676561`
- 本轮不部署，生产仍为 W7 `3e7e2a2d`

## W806 管理台

`web/src/DailyWritingPanel.vue` 已增加：

- 素材模式：Chat / Memory / Literary
- Literary 文学提炼档案选择；未配置时显示不可用，不静默回退 Chat
- 素材明细、缓存/事件/反思计数、partial
- 分阶段费用（提炼 + 作者）、合计报价、剩余请求/额度、系统预算
- 所属账号的 processing 授权命令提示；不伪造确认码
- preview/confirm/operation 传递并冻结 `material_mode`、`extraction_profile`
- 保留作者 Kimi/Mistral 选择、POV、旧文章、已有任务和 unknown 阻断

## 验证

- W8/W4/W5/narration 专项：**56 passed, 1 skipped**
- Vue TypeScript typecheck：通过
- Vite build：通过
- Ruff：通过
- Python 全量：**633 passed / 9 skipped / 21 failed**；失败集中在未安装 Pi node 依赖的 worker 测试与本机监听端口限制，不是 W8 写作路径
- 真实浏览器：未执行；Chromium 本机会话限制未解决
- 实际付费请求：0；真实发送：0

## 阻塞

1. 独立 DeepSeek 提炼 Key/配置缺失，三模式真实盲评无法启动（详见 `VERA-W8-live-pilot.md`）。
2. 生产尚未配置 `DAILY_WRITING_EXTRACTOR_FILE`，Literary 未上线。
3. W806 的未配置/无记忆/缓存/授权/unknown 浏览器路径尚未在真实浏览器执行；不得宣称通过。
4. 未执行 D17，未合 main，未部署。

## 上线步骤（待批准）

1. 配置专用提炼 Key 与 extractor profile，核对费率/身份/网关。
2. 隔离双库完成三模式合成生成与匿名盲评。
3. 通过真实浏览器覆盖 W806 路径，补齐 Chromium 或使用可运行浏览器。
4. 冻结候选 manifest、双库备份、迁移/回滚演练。
5. 用户批准后再切换生产；本轮保持 W7 运行。
