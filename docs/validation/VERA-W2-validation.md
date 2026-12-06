# VERA 每日文学创作 W2 验收

依据 [W2/W3 任务书](../tasks/W2-W3-vera-daily-writing-integration.md)。升级前源码基线为 GitHub `7310015f8c7ede1adcafcd88937ad1ea72bcfcc3`。W1 文学效果待评，D bundle 为本轮工程候选。

| 任务 | 验证内容及证据 |
| --- | --- |
| W201 | [设计](../design/VERA-W2-W3-integration.md)记录权威数据、Journal 捕获点、任务代数、双渠道、W1 复用范围和回滚约束。保存流程使用 Core 的真实入站和回执边界。 |
| W202 | `tests/test_daily_writing_runtime.py` 通过真实 ASGI 入站、实际 Bot 命令、模拟 Adapter 回执写入 31 轮素材，清除原任务正文后再生成。底层 Journal 另验 31 条入站和 31 条已受理回执，重复及 unknown 回执不会增加正文。覆盖独立授权、无授权零调用、撤回途中丢弃结果、reset 后保留本人旧作和 forget 级联删除。 |
| W203 | 同一 scope 和日历日的手动请求、重复扫描只成功调用一次。取消后重建 Core-owned Runtime，原日状态保持 unknown 且另一渠道受独立费用挡板限制。旧程序、候选程序和原数据库回滚均实际运行。 |
| W204 | Fake Provider 断言一次 `complete`、JSON 模式和零工具。断言缺量、费用为零、空材料、未知发送内容、隐藏线索及不同渠道都有明确处理。官方适配器的 HTTP Mock 覆盖成功、307、429。原生请求使用 2,568 输出预算且重复请求只到达内部拦截器。W1 原有合成 fixture 和输出校验仍纳入全量。 |
| W205 | 专项加旧人格合并回归共 **26 通过**，退出 0。真实旧源码进程创建 V11，候选记录文章及 accepted 分片，新旧程序均能读同份库。旧版执行遗忘后再次升级，订阅、文章、任务和分片均为空。数据库完整性与外键检查通过，生成了迁移前私有备份。 |

## 复验

有本地环境和基线源码时，使用以下命令。在仓库中运行，基线需为发布任务时的源码而非复制候选程序。

```sh
BFF_PRE_DAILY_WRITING_SRC=/absolute/old-candidate/src PYTHONPATH=src uv run --locked pytest -q \
  tests/test_daily_writing_runtime.py tests/test_daily_writing_migration.py tests/test_unified_personas.py
```

实际使用同机已有 Python 3.12 虚拟环境并通过 `git archive` 从同树基线导出旧源码，设置 `BFF_PRE_DAILY_WRITING_SRC`。报告中的文章和聊天全部来自测试 fixture。真实供应商请求 **0**，真实消息发送 **0**。

## 验收范围

明确历史时间、版本和可见性的资料可以进入上下文。未得到可靠历史快照的关系投影和动态记忆被排除，关系证据来自授权当日聊天。候选在国际区已配置合约上完成 HTTP Mock，中国区、第三方 Kimi、真实费用及文学效果仍待独立验证。覆盖缺口、上下文超量与迟到的撤回应答按安全路径处理。测试未穷举每一种并发交错、时区转换或崩溃指令位置。
