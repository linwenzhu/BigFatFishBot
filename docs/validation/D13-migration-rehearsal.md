# D13 Mac 迁移与回退演练

2026-12-02，北京时间。仅使用本地私有副本和模拟网关。生产仍运行 `3a7ab3e`。

## 数据演练记录

用 SQLite 一致性备份从正在运行的 v11 数据库读取。每库 41 张原表均在 D13 副本上通过双向逐表对比，完整性通过，外键违规零。当前样本 QQ 有 2 个用户和 4 条人格授权，微信有 3 个用户和 5 条。两端已有的角色文件逐字节一致。全局可用状态与引擎配置未发现冲突。3 份绑定与 3 份游标按字节复制到权限为 0700 的本机隔离目录。生产进程和游标在演练期间继续运行，正式交接需在停服后重新读取最终状态。

上一版 `3a7ab3e` 的实际安装程序分别打开带 D13 附表的回退副本，均正确识别 v11，完整性和外键检查通过。合成回滚演练在微信一片已领取但未确认时，将该片保留为 UNKNOWN、剩余待发片取消，并向旧版去重表登记；旧微信处理器复扫时跳过此事件。

三个候选 LaunchAgent 均用本机 `plutil -lint` 校验。另用独立标签和回环端口加载合成 Core，在强制终止进程后观察到 LaunchAgent 以新 PID 恢复健康。演练结束卸载隔离实例，正式微信、QQ Core、QQ Adapter 及 SillyTavern 的进程均保持运行。

## 正式切换步骤

以下命令和操作仅用于作者批准后的发布窗口。

1. 用候选 Git 提交构建 Python 与 Vue 产物。暂存 QQ 和微信现行版 LaunchAgent、独立渠道预算和管理员作用域、统一角色根、私有剧情根及共享回复策略。保持原 LLBot 和 SillyTavern 服务。
2. 以 `deploy/d13-state.example.json` 和 `deploy/d13-services.example.json` 为模板生成两个 0600 配置。前者的 `qq` 与 `ilink` 指向各自的原库目录，`limits` 是合计模型日次数、Token、微美元上限，渠道覆盖保留原保护。后者的 `ilink_state_root` 指向活跃的微信数据目录。两个配置的发行字段填同一代码 SHA。维持 Core 只监听回环。
3. Core 的私有 `core.env` 提供统一模型及价格、`PERSONA_DIR`、`PLOT_DIR`、`REPLY_DELIVERY_FILE`。设置两条独立的 `BFF_V2_ILINK_TOKEN` 和 `BFF_V2_QQ_TOKEN`。管理凭证沿用独立 `BFF_V2_ADMIN_KEY`。在 `ilink.env` 仅配置 iLink 的 Core Token；在 `qq.env` 配置 QQ 的 Core Token 与既有 OneBot Token。微信凭证只在原绑定目录。
4. 用候选 Python 执行 `scripts/unified-ops.py --config <services.json> render core`，同样渲染 `ilink`、`qq`。用 `plutil -lint` 验证三个 LaunchAgent。采用与原运行目录不同的私有操作目录，保留旧 plist 供恢复。
5. 停机前从新建的只读 OneBot 连接校验 `get_login_info` 与 `get_status.online=true`。旧 Adapter 心跳可能滞后于 QQ 账号的登录状态。QQ 离线时先恢复 LLBot 授权。排空 QQ 当前入站、处理中与发送中的任务，停旧 QQ Adapter 和旧 Core。平滑停止旧微信，确认三个轮询都已结束。整个过程中只有一个轮询进程读取每个绑定。检查没有旧 PID 或重复数据库锁。
6. 使用 `python -m bigfatfish.unified.handoff adopt --qq-root <原QQ库目录> --ilink-root <原微信目录> --backup <新备份目录>`。程序取得两把锁，拒绝未排空任务或全局设置差异，进行一致性备份与校验，并为原微信库写入用途标记。原 SQLite 路径、角色授权及 iLink 游标继续使用。
7. 只启动一份 Core，验证 `/health`、发行版本、数据库、角色及引擎。然后启动 QQ 与 iLink Adapter。分别验证心跳和绑定数、管理台同源鉴权、分片计量与串行发送。最后由作者和已授权账号确认手机收件，平台受理单独记账。

## 出错回退

如果仅单端断线，可以先从后台请求该 Adapter 退出并由 LaunchAgent 恢复，或用本机 `launchctl` 重启对应服务；另一个 Adapter 和 Core 保持运行。

需要回退整套程序时，先停止新适配器并退出共享 Core。在原路径运行 `python -m bigfatfish.unified.handoff rollback --qq-root <原QQ库目录> --ilink-root <原微信目录> --backup <新备份目录>`。优先正常排空；若有崩溃后的微信已领取任务，脚本隔离其回执并防重。遇到 QQ 未排空任务先恢复候选完成审计，禁止重发 UNKNOWN。恢复上一版 Core、QQ Adapter 和旧微信 plist，继续读最近的原路径数据库和游标。备份用于故障恢复核对，日常回退使用实时数据。若发布后修改过全局角色可用性或引擎，回退前核对旧微信的独立控制项，避免把 D13 的新授权规则隐式切回。

[架构与风险](../design/D13-unified-fastapi.md) · [D13 验收](D13-unified-core.md)
