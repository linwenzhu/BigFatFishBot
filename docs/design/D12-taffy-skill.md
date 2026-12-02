# D12 TAFFY v2 原版 Skill 双渠道接入

2026-12-02。微信与 QQ 同用 TAFFY v2、同一程序和 `ace-taffy@0.2.10`。角色 ID 继续使用 `ace_taffy`，渠道、账号、用户和人格作用域保持原有边界。VERA 与 Default 的角色文件保持原版本。

## 上游版本与运行边界

远端 `main` 指向 `b29cfec9c576d24ed7e77283996fde8eb99c0f13`，远端未发布 Git 标签，`meta.json` 标注 v0.2.10。与需求基线为同一提交，无新版内容差异。指定的 11 个 Markdown、上游元数据和 MIT 许可逐字节保存，加一份 SHA-256 清单。Python wheel 包含全部 14 项。 [上游固定版本](https://github.com/ly-xxx/ace-taffy-skill/tree/b29cfec9c576d24ed7e77283996fde8eb99c0f13) · [版本元数据](https://raw.githubusercontent.com/ly-xxx/ace-taffy-skill/main/meta.json)

运行时只从 Python 包内固定文件读取 Markdown，检查版本和摘要。不会安装第三方 Skill，也没有执行、网络、文件写入和数据库权限。原始文件保留上游的采集流程、维护提示和纠错写入格式，字段投影只读取与对话相关的章节。纠错用于理解当前用户反馈，任何全局修改仍由管理员和作者控制。官方链接是静态来源索引，实时信息须由 Core 许可的工具及实际结果支持。

## 原生提示词映射

| SillyTavern 字段 | 原版来源及作用 |
| --- | --- |
| Character Description | `persona.md` 的核心设定及互动方式，`distillation.md` 的稳定人格与偶像、主播定位。 |
| Personality | `SKILL.md` 的自称和对照句式协议，`self-reference.md` 的引用例外，`meow-pattern.md` 的场景预算、长口播落点和禁用情形。 |
| Scenario | 大肥鱼的双渠道共同设定。对话者是雏草姬和模拟直播观众，以弹幕、SC、营业互动交流，长期记忆按观众隔离。 |
| World Info | `profile.md` 的官方入口与角色定位，以及 `sources.md` 的资料优先级。随当前和近期话题激活。 |
| Dialogue Examples | 从 `style-bank.md` 原样选取表达短句，搭配本项目的合成提示。固定示例由原生解析器处理。 |
| Author’s Note 与动态 Prompt | 采用 `expression-dna.md`、`style-bank.md`、`SKILL.md` 和 `correction_handler.md` 的原版场景段落。规则识别游戏、弹幕、营业、纠错、歌词请求、古文、技术及事实核对；短续句可参考上一条用户消息。每轮没有额外场景分类请求。 |
| Core 边界 | 合入 `boundaries.md`，明确非官方 AI 演绎。不能把模拟直播、消费、活动或过去的对话写成现实证据。涉及事实、高风险及明确拒绝时，由应用基础规则优先约束。 |

上游不同段落对普通聊天的喵尾建议有差异，执行以 `meow-pattern.md` 的场景预算为准。角色表达由模型生成，TAFFY v2 跳过旧版 `shape_reply`，保留表情、自然停顿和语气词。渠道长度限制及原来的自然分段、发送回执仍然生效。

## 公共可靠性

- QQ Core 与微信独立进程分别定期校验原生 `PromptManager.js`；两次不可达或指纹错误后，后续消息进入 Legacy。三次连续原生编译失败会熔断 45 秒，再允许单并发恢复编译。模型请求异常与本地运行时故障分开。
- 熔断仅影响后续消息。当前失败不会重新生成或发送，既有 UNKNOWN 和段落回执由 Core 原流程处理。TAFFY v2 回退 Legacy 时仍使用同一原版 Skill 和观众关系。
- 模型输入预算覆盖必需角色、当前用户消息、工具证据和私有数据。工具证据完整保留，否则给出证据不足，不提交模型。可选剧状态、短期联网记录和授权记忆按完整条目进出预算，近期对话优先于新增可选场景。原生组装后再测最终预算、必需字段和实际纳入的历史。保守字节估算与供应商实际 Token 独立。
- 生产日志只记故障阶段、类型、人格版本和健康状态。QQ 管理后台区分配置引擎、当前可用引擎、最近成功生成的引擎、Skill 版号、配置模型及服务商返回的模型标识。返回数据不含提示词正文和用户私聊。

## 双渠道候选部署和回退

1. 等作者批准切换后，在两个渠道使用同一已审核提交及 wheel。分别导出现有 SQLite 一致性备份并保留生产角色、授权、旧配置及最新 iLink 游标。D12 未改数据库版本。
2. 使用同一份 `characters/taffy/v2/ace_taffy.json` 原样暂存，先在独立目录加载。保留两套 v1 文件、现有 VERA 文件和私有剧情库。不要把 v1 与 v2 的同名配置放进同一个活动角色目录。
3. 排空 QQ 和微信各自的现有消息，分别加载候选。检查双方角色和 Skill 版本、独立模型预算、权限以及独立收发。启动顺序和进程取证沿用既有 [双渠道发布流程](../validation/D11-dual-channel-release.md)。
4. 发生角色问题时，两端均恢复 v1 文件并重新加载角色，保持数据库、人格 ID 和已有记忆。运行时故障可先回退 Legacy 保留当前 TAFFY v2。回退后逐端检查在线和出站回执。
