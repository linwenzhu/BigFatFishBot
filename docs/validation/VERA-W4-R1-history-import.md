# W4-R1 已授权历史素材补录验收

日期：2026-12-07。仅处理用户确认授权的 QQ owner 与 iLink friend1（VERA / `shen_jianwei`）。未调用模型、未发送消息、未激活每日自动任务、未改变 1 元预算与聊天模型。

## 权限与范围

- 现行 `users`：两 scope 均 `state=allowed`、`consent=1`；`persona_grants` 含 `shen_jianwei`；创作订阅 `model_policy=4`、`model_since/manual_since/review_since` 非空。
- 用户书面确认两账号历史素材授权；未生成/伪造当事人确认码，未回填同意时间。私有 allowlist 仅包含两个 scope、channel、role_version=13、retention=72h，权限 0600。
- 历史补录使用独立 `dw_history` 授权范围记录（scope、consent revision、generation、profile 指纹、起止、导入时间），未倒填 `since/model_since`，未改原始事件时间。
- 仅导入现仍存在且落在当前 72h 留存/授权范围内的 `turns` 正文；较早内容未发现（v13 历史轮次日期见下），无备份/日志恢复。

## 代码修复

1. `dw_material.history` 标记 + `dw_history` 表；`preflight`、`available_days`、`prepare_day` 共用同一历史范围过滤。
2. 修复历史分支未限制所选自然日 `start` 的缺陷：12-07 不再错误包含 12-06 素材。
3. 维护入口 `scripts/w4_history_import.py`：默认 dry-run；`--apply` 事务写入；只接受私有 allowlist；稳定来源去重（`u:`/`v:` 与 `hist:`），重复运行无新增；过期按真实消息时间计算。
4. 修复 `INSERT INTO dw_material SELECT` 列数（新增 history 列后实时采集失败）与旧表迁移；新增 2 项历史导入测试。

## 实际导入结果

| scope | 日期 | 用户条数 | 助手条数 | 合计 | 说明 |
| --- | --- | --- | --- | --- | --- |
| QQ owner | 2026-12-07 | 17 | 20 | 37 | 其中 4 条为开启后实时采集，33 条为历史补录；全部 partial |
| iLink friend1 | 2026-12-06 | 1 | 1 | 2 | 均为历史补录；partial |

- dry-run：QQ importable 33、existing 4、skipped 1（重复）；iLink importable 2、existing 0、skipped 0。
- apply 后再次 dry-run：imported 0、existing 39、skipped 36（重复/已存在），证明幂等。
- `dw_jobs=0`、`dw_usage=0`；真实模型请求 0、发送 0；`auto_enabled=false`、`delivery=true`。

## 管理端预检

```text
QQ  dates: [{"day":"2026-12-07","count":37}]
    12-06 preview: count=0 reason=material_unavailable
    12-07 preview: count=37 partial=true reason=null
iLink dates: [{"day":"2026-12-06","count":2}]
    12-06 preview: count=2 partial=true reason=null
    12-07 preview: count=0 reason=material_unavailable
```

两个日期均可选，生成按钮将启用；历史素材按 partial 呈现，预计费用仍按 1 元预算内报价（CNY 486,624 微单位，系统约 77,860 microUSD）。未创建任务。

## 发布与回滚

- 源码 `96a369d3dd9a7e6d6e86de2abc34141ad8e0f76e`；候选 `maintenance/vera-w4-candidate-96a369d3/app`，520 项 manifest 全过，manifest SHA-256 `62fb11ce3745b926f42b79c70de3a22ceddab1605effa3d407c9abde41297020`。
- 生产 release `~/Library/Application Support/BigFatFishBot-D16/releases/96a369d3`；QQ/iLink online/backlog 0，`active=pi/effective=pi`。
- 回滚：删除 `dw_history` 对应范围并删除 `dw_material WHERE history=1 AND scope=…`（事务、先备份）；既有实时素材、聊天、回执、文章不受影响。业务代码回滚到 `09b5674` 或上一 release，数据库 schema 11 保持兼容。

## 未执行/剩余

- 未生成文章、未发送任何消息、未开启每日自动推送。
- 仅 72h 留存范围内有 v13 原始轮次；更早内容不存在于当前 `turns`，无法补录。
