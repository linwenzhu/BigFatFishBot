# VERA W8 发布候选准备（P4/W807）

## 候选

- 分支：`dsh/vera-w8-release`
- 核心基线：`3b88cdb57b740222a89f8cd785c65474a2e602ce`
- 管理台：`web/src/DailyWritingPanel.vue`（素材模式/提炼档案/费用）
- 实验 runner：`scripts/vera_w8_live_pilot.py`
- 真实盲评：见 `VERA-W8-live-pilot.md`，三篇已生成、匿名待评分
- 本轮**不部署**；生产仍为 W7 `3e7e2a2d`，Skill 1.4.0

## W806 管理台

已增加 Chat / Memory / Literary 模式、提炼档案、素材明细、缓存/事件/反思计数、分阶段报价、剩余请求/额度、系统预算、processing 授权命令提示；preview/confirm/operation 传递并冻结 `material_mode`、`extraction_profile`。未配置提炼器时明确提示，不静默回退 Chat。

## 验证

- W8/W4/W5/narration 专项：**56 passed, 1 skipped**
- Vue TypeScript typecheck：通过
- Vite build：通过
- Ruff：通过
- Python 全量：**633 passed / 9 skipped / 21 failed**；失败均为 Pi node 依赖/本机监听端口环境问题
- 真实浏览器：未执行（Chromium 本机限制未解决）
- 真实请求：**5 次**（含 1 次失败 Chat）；成功批次实际 336,933 microCNY；无生产发送
- 真实作品：3 篇匿名，待用户评分

## 上线阻塞

1. 用户尚未评分；不得以单案例宣称模式或文学质量已验证。
2. W806 未在真实浏览器覆盖三模式/授权/无记忆/缓存/unknown/浏览器 console；不得宣称通过。
3. 生产专用提炼配置、真实用途授权、候选双库迁移/回滚演练尚未完成。
4. 未执行 D17、未合 main、未部署。

## 上线步骤（待批准）

1. 用户评分并确认模式/Skill。
2. 补齐真实浏览器测试与隔离双库迁移/回滚。
3. 冻结候选 manifest、备份、生产配置与专用提炼 Key；另行批准切换。
