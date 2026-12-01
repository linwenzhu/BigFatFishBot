# TAFFY V1 T01 · 来源目录

2026-12-01。从 [R02 的 34 条索引](../R02-ace-taffy-vup.md)出发，补充 5 个微博入口、4 个早期样本、17 个第三方候选索引、3 个长回放入口和 1 个第三方数据卡，总计 **64 条来源元数据**。当前编目中选了 9 小时 36 分 24 秒候选窗口。这是计划范围，含尚未取得的、待核视频位置和用于定位的摘要区间。

| 优先用途 | 代表来源 | 证据及处理结果 |
| --- | --- | --- |
| P0 普通闲聊与回放 | T23 的 2025 年 12 月 6 日第 1 段。L01 的 2026 年 7 月 30 日杂谈。L02 的 2025 年 5 月 9 日回放。L03 的 2026 年 3 月 18 日全场。 | 可从公开索引定位回放和部分时长。未取得可以导入工程处理的文件。 [T23](https://www.bilibili.com/video/BV1Jf2HBLEpb/) · [L01](https://www.bilibili.com/video/BV19m3t6PEA6/) · [L02](https://www.bilibili.com/video/BV1q9VDzxENh/) · [L03](https://www.bilibili.com/video/BV1QKwBzSEXf/) |
| P0 电台与联动 | T20 棉花糖回。T21 莫小燃联动。E03 阿梓与塔菲剪辑。T24 2026 年 7 月 26 日回放索引。 | T20/T21 的匿名元数据请求返回 412，Safari 正常访客访问可播，分别为 1:01 和 2:17。独立字幕按钮要求登录。E03 保持为多说话人的候选。T24 的机器摘要可定位认真回应、游戏反应和即兴话题。摘要未录为本人发言。 [T20](https://www.bilibili.com/video/BV16F411X7ZA/) · [T21](https://www.bilibili.com/video/BV1nH4y1C7vy/) · [E03](https://www.bilibili.com/video/BV1Kf4y1T7ws/) · [T24](https://acetaffy.org/index.php?title=2026年07月26日直播总结) |
| P1 官方文字 | 微博动态、B 站官方投稿标题和简介、官方自介视频简介。 | 19 个可溯源短篇或短引文完成文字核对。部分微博依赖公开索引，采集范围止于可见的短文本。 [微博](https://weibo.com/acetaffy) · [2024 自介](https://www.youtube.com/watch?v=a8C8H-sY5ls) |
| P1 官方字幕 | T33 《恶意》。2024 官方问答公开的提问素材。 | 《恶意》官方页面正常访客播放，片长 1:36:33。画面内嵌主播粉字和游戏白字，已核对若干画面，未取得可独立导出的字幕文件。问答素材说明面向参与该问答的创作，暂未确认可将整段语音作为另一个项目的语料。 [《恶意》官方索引](https://www.bilibili.com/list/1265680561?bvid=BV1uU5J6GEPT&oid=116550849796152) · [问答素材说明](https://www.youtube.com/watch?v=a8C8H-sY5ls) |
| P2 纪念活动和高光 | 两版官方 Q&A、生日视频、纪念歌、早期出道回剪辑。 | 主体用于事实与公开表演对照。版权不明的歌词、BGM 和节目全文均未入库。 [早期 Q&A](https://www.youtube.com/watch?v=rJaF8CGeIaQ) · [生日投稿](https://www.bilibili.com/video/BV1E2uh6yE1u/) |
| 暂缓形态 | 明确为小菲的 T10、T19、T22，以及角色形态尚待分辨的窗口。 | 仅记录入口，保留在 V1 口语统计范围外。 |

## 第三方项目审查

- 固定阅读 `ace-taffy-skill` 提交 `b29cfec9c576d24ed7e77283996fde8eb99c0f13`，核对 `persona.md`、四份参考规则、两份转写索引、工具目录和 MIT 声明。参考了原始转写、质量审计、分级筛选和索引分开的流程。生成风格规则仍是该项目的设计。 [审查提交](https://github.com/ly-xxx/ace-taffy-skill/tree/b29cfec9c576d24ed7e77283996fde8eb99c0f13) · [MIT 许可，© 2026 ly-xxx](https://github.com/ly-xxx/ace-taffy-skill/blob/b29cfec9c576d24ed7e77283996fde8eb99c0f13/LICENSE)
- 上游 `sources/processed/training/` 实际公开的是筛选 TSV 和统计 JSON，没有完整转录。多个权重版本与复评条目按 BVID 去重后有 17 个索引。上游标记的推荐记录数及评分只保留为外部线索，无本项目语音样本。 [公开转写索引](https://github.com/ly-xxx/ace-taffy-skill/blob/b29cfec9c576d24ed7e77283996fde8eb99c0f13/sources/processed/training/selected_transcripts.tsv) · [上游统计](https://github.com/ly-xxx/ace-taffy-skill/blob/b29cfec9c576d24ed7e77283996fde8eb99c0f13/sources/processed/training/summary.json)
- Hugging Face 的 `KYOU-0/Ace-Taffy-voice` 数据卡说明由直播转写并修正，显示 1,857 行。本次未确认原录播的再利用授权，未下载音频或完整文字表，也未纳入统计。 [数据卡](https://huggingface.co/datasets/KYOU-0/Ace-Taffy-voice)
- 上游下载和刷新工具包含面向平台的访问逻辑。本工程使用独立本地导入实现，只收录来源文件与公开元数据索引。可播放、可索引、可抓取和有授权进入语料分别记录。 [上游采集工具](https://github.com/ly-xxx/ace-taffy-skill/tree/b29cfec9c576d24ed7e77283996fde8eb99c0f13/tools) · [YouTube 平台条款](https://www.youtube.com/t/terms)

准确入口、未确认时长、当前状态、权利和分组选自 [来源清单](../../../research/taffy/sources/sources.jsonl)。其中 `unavailable` 表示本环境直取失败，`search_index_only` 表示可核的是公开搜索材料，`upstream_index_only` 表示可核的是第三方索引，`public_metadata` 表示有公开详情。另有 public_burned_in_caption 和 public_playback_caption_login 记录普通访客播放实测。匿名元数据请求对七个 BVID 返回 412。通过官方下载或资料持有人交付的文件仍可走本地导入。 [B 站用户协议](https://www.bilibili.com/blackboard/protocal/licence.html) · [直播回放功能说明](https://www.bilibili.com/blackboard/era/q9k5jdgJKZ4oFzUW.html)
