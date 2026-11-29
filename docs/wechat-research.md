# 微信渠道调研

调研日期 2026-11-29。审阅了两个仓库 HEAD 的实际检出源码。

- [腾讯 OpenClaw 微信插件 ffc7ae1](https://github.com/Tencent/openclaw-weixin/tree/ffc7ae1686e84da944579af37f4fbef522183688) 的 README、协议文档、扫码、账号存储、监控和发送源码。插件逐账号授权和保存凭证，以账号/渠道/对端划分私聊。长轮询使用账号专属游标，回复传入该私聊的 context_token。官方源码包含常规扫码、异主绑定实名票据以及平台要求时的手机 PIN。插件需要 Node.js/OpenClaw，作为协议核对来源。
- [OpeniLink Python SDK ccb3b46](https://github.com/openilink/openilink-sdk-python/tree/ccb3b46337acc0aad01d83329b4f298048ae1ac3) 的 README、项目声明、auth、client、types、monitor、HTTP transport。代码版本 0.1.1，Client 按 token 划分，支持常规扫码及同步轮询和发送。README 的 requests 依赖与当前源码不一致。SDK 默认 monitor 先保存游标后调用同步 handler，回调异常会被捕获。SDK 的发送方法也不解释 HTTP 200 中的业务错误。本项目调用 SDK 单次拉取和发送，并补上业务错误检查、异步队列、游标提交和独立凭证管理。SDK 当前使用旧 GET 二维码接口，且不处理异主验证票据、PIN 或登录重定向。本项目按腾讯协议实现实名授权票据获取与轮询、好友二维码 POST、手机 PIN 和微信域名内重定向。轮询及业务回复继续使用锁定的 SDK。异主绑定已由两个真实扫码人完成，详细证据见 [微信多人验收](wechat-multiuser-acceptance.md)。
- iLink 的普通用户在自己的微信「微信 ClawBot」会话向绑定的机器人发第一条消息。给扫码者的个人微信发普通好友私聊不会进入 iLink。多个好友分别扫码可在同一 Python 实例运行；每个账号独立凭证、断点和会话。两台手机、灰度资格、实际过期和当前账户策略必须真机确认。[Qwen Code 微信渠道文档](https://qwenlm.github.io/qwen-code-docs/zh/users/features/channels/weixin/)
- 多人共享入口使用企业微信「微信客服」链接或二维码，普通微信好友打开后先发消息，再由同一个客服账号回复。企业管理员配置 API 权限、回调 HTTPS 和出口可信 IP。所接客服账号需处于支持 API 回复的接待状态。平台通常允许用户发消息后 48 小时内下发最多 5 条，受主体验证、账号状态及风控影响，按实际接口返回处理。接收流程是加密事件通知后用 sync_msg 拉取，平台保留最近 3 天记录。[腾讯产品资料](https://training.tencentads.com/uploads/202409/aTxHiT6N_YrvUZM.pdf) [企业微信读取接口](https://developer.work.weixin.qq.com/document/path/94670) [企业微信发送接口](https://developer.work.weixin.qq.com/document/path/94677)
- 微信公众号需要关注或进入公众号会话，也有客服时限和权限。个人微信桌面自动化、逆向个人号协议及非官方代登方案的稳定性和账号风险不可控，本项目使用前述两条接入路径。
