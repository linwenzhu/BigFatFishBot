# D11 SillyTavern 双人格接入设计

## 生效范围

VERA 和 TAFFY 共用 SillyTavernEngine，Default 使用 LegacyEngine。两个角色分别保存原生选项。Legacy 保留给两个人格临时回退。真人发布需要两个人格分别完成质量验收，并由作者批准切换。

## 引擎边界

Core 按用户、渠道账户、人格 ID、人格版本和 turn ID 准备不可变快照。角色关系、场景、表达、候选示例及可见世界知识使用独立字段。近期历史、授权记忆、公共工具证据和角色状态通过结构化请求传递。作者库在 Core 内解析，浏览器只能看到允许暴露的内容。Core 继续负责工具结果引用、安全过滤、分段、回执和记忆来源记录。已经受理或送达的内容仍由出站事务维持一致性。

候选复用上游 `82b64a45c34facbc98ff4b9f33c067d3ccab6a17` 的角色卡字段、Prompt Manager、World Info、Author’s Note 和原生示例解析。Core 保持一个无界面 Chromium 进程，每次编译使用一次性隔离上下文，限并发。原生数据目录与 Core 隔离。允许浏览器读取回环静态资源和必要的初始化接口，拦截设置写入、WebSocket、对外请求和原生模型调用。分词在回环适配层使用保守字节估算，与 DeepSeek 实际 Token 统计分开。角色卡、对话和记忆作为临时编译输入，不需导入 SillyTavern 磁盘。原生上游独立运行，未复制进项目。 [上游源码与许可证](https://github.com/SillyTavern/SillyTavern/tree/82b64a45c34facbc98ff4b9f33c067d3ccab6a17)

角色核心、关系、场景、口吻、提醒、固定示例及经过配置的 Author’s Note 在最终消息中逐项检查。角色世界书按当前词和近期三条消息激活，限制递归和预算。TAFFY 的检索复用已有样例线索及当前和近期对话相关性，语料支持既有作者整理的表达线索和合成示例。无需额外语义检索服务。动态示例可每人格独立关闭。原生角色提醒维持关系与场景，结构化状态由原有签名和独立校验约束。 [World Info](https://docs.sillytavern.app/usage/core-concepts/worldinfo/) · [Author’s Note](https://docs.sillytavern.app/usage/core-concepts/authors-note/)

每轮调用在出站前累计预留请求数、输入和输出 Token 与金额，继续遵守现有模型日用量。已发出的失败或取消模型请求可能计费。Core 在调用前和交付前复核授权，生成期间监测用户授权、撤回、封禁和人格变化。引擎超时或异常终止由已知失败路径处理，回退针对后续请求。长驻进程统一关闭，空闲人格版本有回收。浏览器上下文编译结束立即销毁。生成过程日志只记录人格版本、错误类型及时延元数据。

## 持久配置与操作权限

SQLite v11 新增 `conversation_profiles` 和 `conversation_pilots`。已登录的本机管理员经同源、CSRF 和独立确认后保存设置与试用授权，同事务写入脱敏审计。普通用户访问权限保持独立。配置包含引擎、仅试用、采样参数、输出上限、Author’s Note、世界书和动态表达开关。没人获准试用时，只有直接批准启用才会变更用户实际引擎。撤回隐私同意会清掉试用资格及待发内容。最近实际运行版本和错误数为进程级诊断，切换配置和试用名单重启后仍有效。

管理员可把人格引擎改回 Legacy，后续请求立即生效。程序仍使用 v11 和原有聊天数据库。只有回退至无法读取 v11 的旧二进制时，才使用维护窗口内已验证的 v10 一致性备份，并独立保留 v11 文件用于核对切换后数据。

## 隔离部署演练

1. 以固定 Git 提交检出独立的 SillyTavern 上游工作树，执行 `npm ci`。启动脚本核对提交及跟踪文件，在绝对路径的新运行目录启动回环服务。
2. 候选工作树执行 `uv sync --locked --extra sillytavern`。使用明确的 Chromium 路径，或通过对应 Playwright 版本安装其 Chromium。在隔离 Core 环境设置 `SILLYTAVERN_URL=http://127.0.0.1:18755` 和可选 `SILLYTAVERN_CHROMIUM`。
3. `deploy/run-sillytavern-candidate.sh /abs/pinned/sillytavern /abs/private/data 18755`。保留 v10 一致性备份，先用副本验证 v11。Core 只有在正式模型配置输入输出单价时允许启动付费的新引擎。
4. 在独立管理台为两个角色选择 SillyTavern 并开仅试用，分别授权测试用户。验证用户切换 VERA、TAFFY、Default、独立长期记忆、接入引擎和最小回退。生产 QQ 和微信由作者另行批准切换。

[第四轮实测](../validation/D11-dialogue-round4.md)
