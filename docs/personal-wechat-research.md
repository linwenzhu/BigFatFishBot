# 普通个人微信号接入调研

调研日期 2026-11-29（北京时间）。目标是好友搜索普通微信号或扫描普通好友二维码，在原生私聊直接收发。候选均依赖用户本人在官方桌面客户端登录。版本为公开发行版、仓库声明或包元数据，表中明确区分。仓库活跃时间采用 GitHub 记录的最近 push 日期，源码能力只代表静态结果。

## 候选比较

| 候选 | 版本、维护及许可 | 私聊监听、身份与回复 | 平台和当前客户端 |
| --- | --- | --- | --- |
| **wx-gui** | 源码声明 0.1.0，最近 push 2026-04-17。MIT，源码可免费使用。 | PySide6 任务页定时轮询可见会话、未读角标，可打开会话读消息并自动回复。依赖 OCR、会话标题与文字指纹。激活后按标题相似度校验，可能错配同名、相似名或复读消息，也可能漏掉不在可见区域的会话。 | macOS，Python ≥3.9，辅助功能及按启动方式取自动化权限。OCR 还依赖截屏权限。Apple Silicon 路径有原生框架基础，当前微信 4.2.1 构建 270597 未验。 |
| **wechat-mac-automation** | 源码声明 0.2.0，最近 push 2026-06-01。MIT，源码可免费使用。 | Python API、CLI、MCP 提供查找、按聊天名读取和发送。AX 界面加截图坐标，主要是主动调用，没有可靠的全好友事件流或收件人稳定 ID。调用时应由外部程序串行占用界面。 | macOS，Python ≥3.12，已登录的会话和辅助功能；截图能力受系统权限约束。Apple Silicon 原生框架可用，你的客户端构建未验。 |
| **dustin573/wechat-mcp** | 源码声明 0.3.1，最近 push 2026-08-20。MIT，源码可免费使用。 | AX 侧栏扫描能对比预览、显式标记同名；可读消息区并合成点击及发送。无录屏权限时消息发送者为 UNKNOWN。源码核查发现 `reply_to_messages_by_chat` 接收聊天名，同名定位可能打开第一项，也可能误把同名的当前会话当目标。预览不是完整消息流，无稳定消息 ID。 | macOS，Python ≥3.12；项目声明微信 4.x。Apple Silicon 无已知架构依赖障碍，4.2.1 构建 270597 的 AX 结构和录屏判别仍待真机。 |
| **wxauto-mcp-mac** | 源码声明 0.1.0，最近 push 2026-06-03。MIT，源码可免费使用。 | AppleScript / System Events 提供 `check_unread`、可见消息读取和按联系人名发送。强制微信前置，用剪贴板粘贴。搜索默认首条匹配，不能稳定区分重名。 | macOS，Python ≥3.10 和系统 osascript。Apple Silicon 可使用该系统组件，仓库没有验证本机客户端构建。缩小到 Dock 可能无法操作。 |
| **wx4py-macos** | PyPI 与源码均为 0.2.1，仓库最近 push 2026-05-10。AGPL-3.0-or-later，源码可免费使用，复用须评估合并和网络提供服务的许可证义务。 | 通用客户端有窗口消息读写；上游自动回复入口明确只监听配置群和被 @ 事件。没有普通好友多路监听证据。读取或发送会激活前台。源码和文档的群日志会记录消息，无法直接满足本项目的数据处理边界。 | macOS ≥12、Python ≥3.9、微信 4.x。Apple Silicon 依赖 PyObjC 和原生界面，4.2.1 构建 270597 未验。 |
| **Windows wxauto4 / wxautox4 Plus** | PyPI 免费版 41.1.7（2026-09-01），Plus 41.2.3（2026-11-03，北京时间）。两者当前发行无 sdist，核查到的轮子为 Windows x64，未核实可复现核心源码。Plus 需购激活码，官网 FAQ 称更新订阅期一年、激活码对应一台电脑，公开条款未给固定价格。 | 免费版可切聊、读窗口和发送。Plus 的 `AddListenChat`、`GetNextNewMessage`、`KeepRunning` 支持已选会话监听，回调有 Chat 对象。昵称选窗仍要核验对象；未验证 ID 在改名、重登后稳定。官方文档要求涉及第三方的交互具备人工确认等控制。 | Windows 10/11、Server 2016/2019/2022，有登录桌面。免费文档支持到微信 4.1.8.107，Plus 文档仅给 4.1 系列，4.2.x 无所查官方兼容承诺。Mac M3 需单独的 x64 Windows 机器，或在 Windows ARM 虚拟机中另行验证 x64 客户端和轮子仿真，Linux 无原生运行路径。 |

来源按表序排列。[wx-gui 源码](https://github.com/dingliang/wx-gui) · [wechat-mac-automation 源码](https://github.com/voidvon/wechat-mac-automation) · [dustin573 源码](https://github.com/dustin573/wechat-mcp) · [wxauto-mcp-mac 源码](https://github.com/S7arFish/wxauto-mcp-mac) · [wx4py 客户端源码](https://github.com/a6996660/wx4py-macos/blob/master/src/client.py) · [wx4py PyPI](https://pypi.org/project/wx4py/) · [wxauto 环境](https://docs.wxauto.org/docs/install.html) · [wxauto 监听接口](https://docs.wxauto.org/docs/class/WeChat.html) · [免费版 PyPI](https://pypi.org/project/wxauto4/) · [Plus PyPI](https://pypi.org/project/wxautox4/) · [wxauto FAQ](https://docs.wxauto.org/docs/issues.html) · [商业授权](https://docs.wxauto.org/legal/commercial-license.html)

## 运行和恢复边界

五个 Mac 项目都依赖登录的 GUI 会话。应用进程可以常驻，读写仍受窗口、焦点、界面滚动和系统权限约束。锁屏、睡眠、切入其他空间、窗口最小化、网络中断、登出和版本更新均应分别验收。静态审阅没有发现可证明锁屏或睡眠时仍持续收发、解锁后完整补发或重新登录完成的机制。Windows 同理要验证交互桌面及 RDP 关闭后的 UIA 能力。Linux 云主机可以运行 Python 核心，当前候选的桌面适配器必须驻留 Mac 或 Windows 会话。这意味着合规放行后也需要单独的桌面服务，不能用常规无头 Linux 替代。 [Apple 辅助功能权限说明](https://support.apple.com/guide/mac-help/allow-accessibility-apps-to-access-your-mac-mh43185/mac) · [wx4py 已知限制](https://github.com/a6996660/wx4py-macos#存在的不足)

路由优先于收发成功率。模型处理可以并行，任何单次 GUI 的读、切聊、核对和发消息必须串行。只有能重新验证当前普通账号和唯一会话身份，才发送消息；同名、改名、识别不确定、焦点变化或无法确认账号时暂停。侧栏标题、OCR 字串和群昵称不足以作为数据库的 `sender`。可在受控试验中校验两位好友的独立本地映射，若无法使用客户端公开界面可靠区分目标，则放弃该驱动的自动发送。 [dustin573 路由实现](https://github.com/dustin573/wechat-mcp/blob/main/src/wechat_mcp/mcp_server.py) · [wx-gui 原生驱动](https://github.com/dingliang/wx-gui/blob/main/app/automation/drivers/accessibility_driver.py)

## 平台规则和实际证据

《腾讯微信软件许可及服务协议》8.2.1.6 涵盖未经腾讯授权的第三方软件对界面、数据的自动化访问和控制。8.5 涉及账号功能限制、封禁等处理。普通账号本人同意、好友同意、MIT 授权及 macOS 辅助功能权限分别解决不同问题。本轮没有取得适用于此自动回复场景的平台许可。按任务限定，实际登录、UI 自动读取和自动回复没有启动。Hook、私有协议、聊天库密钥提取与降低系统保护不作为验证手段。 [微信协议](https://oper.my-qcloud.com/cgi-bin/readtemplate?lang=zh_CN&s=default&t=weixin_agreement) · [wxauto 可接受使用政策](https://docs.wxauto.org/legal/acceptable-use.html)

本机只读检查读取到 macOS 26.6.2（25G83）、Darwin arm64、微信 4.2.1（270597），微信执行文件为原生 arm64/x86_64 Universal。调用 `AXIsProcessTrusted` 与 `CGPreflightScreenCaptureAccess`，当前执行宿主均返回 `False`；权限随实际启动宿主而变。检查没有读取真实聊天、请求权限或修改系统设置。未登录独立号、未添加测试好友、未实发 /ping、未验证重启、掉线、锁屏和睡眠恢复。

## 推荐、备用和修改范围

先确认平台许可。如果放行，首个 Mac 验证候选选 dustin573 的 AX 侧栏和读取逻辑，复核稳定身份后只使用必要的最小能力。对照 wx-gui 的轮询实现可复核可见会话遗漏，但其 OCR 模糊比较不能用于发送目标判定。Windows wxauto4 / Plus 是有合规授权、独立 Windows GUI 机器和兼容客户端的备用，先用免费版观察能力，购买 Plus 的决定取决于两会话监听和身份核验结果。当前没有可推荐上线的普通个人微信自动化方案。

真机验收通过后，预计新增 `src/bigfatfish/channels/personal_wechat.py`、少量入口和配置、调度与故障测试。需先证明身份映射、同名和改名安全、消息去重、睡眠和重启可恢复。独立账号登录、两位好友添加及发送测试文字由用户操作。完整验收与证据表见 [渠道可行性](channel-feasibility.md)。
