# TAFFY V1 T02 · 本地转写验证

## 实际语料进度

Safari 访客页面能观看首批公开视频。T33 核对了 2 条可归因内嵌主播字幕，T20/T21 的独立字幕功能要求登录。没有将可播放页面计作已取得音频文件。代表性 30 分钟真实音频试验暂需来源明确且可导出的字幕或音频。 [《恶意》官方投稿](https://www.bilibili.com/video/BV1uU5J6GEPT/) · [电台切片](https://www.bilibili.com/video/BV16F411X7ZA/) · [联动切片](https://www.bilibili.com/video/BV1nH4y1C7vy/)

## M3 对照

平台为 Apple M3、16 GB、Python 3.12.14。依赖在独立 uv 环境安装，使用 mlx-whisper 0.4.3 与 imageio-ffmpeg 0.6.0 提供的 FFmpeg 7.1。权重来自 MLX 社区，推理使用已下载的固定版本。本机合成普通话控制音频为 12 句、61.30 秒（含停顿）、190 个归一化参考字符，其中 10 个术语和 2 个“喵”。分别对同一组短句启用和关闭热词。 [MLX Whisper](https://pypi.org/project/mlx-whisper/) · [Tiny](https://huggingface.co/mlx-community/whisper-tiny/tree/78c52ab98ca87f570bc57ad852e15ef7060f9f76) · [Small](https://huggingface.co/mlx-community/whisper-small-mlx/tree/45f3915923c7a79a5a5b5a7d909d39aeb0e5630e) · [Large-v3-turbo](https://huggingface.co/mlx-community/whisper-large-v3-turbo/tree/a4aaeec0636e6fef84abdcbe3544cb2bf7e9f6fb)

| 模型 | 热词 | 字符错误 / 190 | 术语命中 / 10 | “喵”命中 / 2 | ASR 耗时 | MLX 峰值 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Tiny | 关 | 78 | 1 | 0 | 0.76 秒 | 331 MB |
| Tiny | 开 | 72 | 3 | 0 | 0.69 秒 | 368 MB |
| Small | 关 | 16 | 4 | 2 | 4.72 秒 | 1,230 MB |
| Small | 开 | 5 | 10 | 2 | 2.61 秒 | 1,230 MB |
| Large-v3-turbo | 关 | 12 | 4 | 2 | 9.44 秒 | 2,146 MB |
| Large-v3-turbo | 开 | 7 | 8 | 2 | 8.10 秒 | 2,146 MB |

字符错误是去标点空白、统一 Unicode 形式后对整段计算的插入、删除及替换数。运行在独立进程，耗时受同机磁盘缓存、负载与模型初始化影响。Tiny、Small、Turbo 的最大 RSS 区间约为 382–389、633–887、547–1,843 MB，另报 MLX 峰值。Base 权重下载发生连接提前关闭，未进入对照。

- Small 在两次运行都能找到 12 个一对一的片段。参考切片按合成声音文件拼接边界定义，起点误差中位数约 0.078 秒，终点约 0.888 秒。后者受尾部静音与字幕归段影响。
- Turbo 无热词时 10 个片段能一对一比较，开热词后只有 4 个。时间覆盖存在跨句合并，尚需看真实场次的对齐差异。
- 优先用原字幕。没有字幕的真实音频首轮用 Small + 热词形成候选，再对难段抽检 Turbo。保留两套原始结果，校对时检查人名、术语、语气词、他人发言和重叠段。真实录播的噪声、多人混音和语速均未测。

在独立控制目录走通从本地媒体经 FFmpeg、ASR 到 L1 的全过程。从合成轨第 4 秒裁 20 秒，导出 4 条，全部沿用源时间偏移，身份保留 unknown 和 synthetic_control。控制音频与输出仅保存在本机专用目录，不计入任何塔菲语料行数。未请求付费 API。

离线复跑入口为 `research/taffy/scripts/benchmark_asr.py`，调用 macOS 内置普通话声音生成固定句子。
