# TAFFY V1 公开语料工程

本阶段覆盖 T01–T03 和 T04 的基础统计。目标对象为 VUP 永雏塔菲的公开账号及公开演出。未来交流场景为一对一微信私聊，初始关系为熟悉的网友。研究成果与正在使用的人格、数据库和进程隔离。

## 数据位置

- [来源清单](sources/sources.jsonl)存放 64 个来源的元数据、采集状态、权限判断、已知时长与候选时间段。候选区间是计划，采集量见报告。
- [语料格式](schemas/segment.schema.json)和[来源格式](schemas/source.schema.json)提供下游字段定义。时间轴使用毫秒，来源目录内的候选区段使用秒。
- 私有根目录在本机与本工作树并列的 `taffy-v1-private`，权限 0700。完整文本、媒体、原转写、听校决定和留出集正文只在这里。
- [公开统计](analysis/style-statistics.json)、[单独导出的开发集统计](analysis/development-statistics.json)、[开发集代表样本指针](analysis/representative-index.jsonl)、[场次划分](evaluation/split.jsonl)、[留出集指针](evaluation/holdout-index.jsonl)仅提供聚合数字或索引。
- [语料质量](../../docs/research/taffy/corpus-report.md)、[来源可达性](../../docs/research/taffy/source-inventory.md)、[转写实验](../../docs/research/taffy/transcription-report.md)、[基础语言分析](../../docs/research/taffy/style-statistics.md)。
- [第二轮真实语料审计](../../docs/research/taffy/round-2.md)记录本机下载的 1,857 条录音和同源字幕、双模型对照及人工听校状态。录音、字幕正文和依据可在私有目录的 `round2` 子目录核对。
- [第三方资源与语料补充](../../docs/research/taffy/supplement-resources.md)记录新增 WAV、周年 SC 互动候选、游戏画面字幕和语音盒。有 [补充来源清单](sources/supplement-sources.jsonl)和[实际聚合统计](analysis/supplement-statistics.json)。完整记录位于私有目录 `supplement`。

## 在许可范围内采集

在本工作树根目录运行。Python 3.12 的标准库即可完成文本导入、字幕解析、校对、标注和统计。

```bash
taffy_data=../taffy-v1-private
mkdir -p -m 700 "$taffy_data"
python3.12 research/taffy/scripts/taffy_corpus.py --private-dir "$taffy_data" \
  collect T33 /path/to/approved.srt --kind subtitle --rights source_approved \
  --permission '填写字幕提供方和允许本地转写/分析的出处'
python3.12 research/taffy/scripts/taffy_corpus.py --private-dir "$taffy_data" stage
python3.12 research/taffy/scripts/taffy_corpus.py --private-dir "$taffy_data" \
  build --reviews "$taffy_data/l2/review-decisions.jsonl"
```

使用平台或作者明确指定的下载入口，或用户有权交付的本地文件。脚本从本地接收素材，未实现 B 站下载、登录、Cookie 或提权。 `--kind public_text` 输入 JSONL，每条含 `text`、`medium`（`post_excerpt` 、`publication_title` 或 `visual_caption`），可加 `context`、`trigger`。画面字幕需填写 `observed_at_ms`，校对依据以 `visual_caption:` 开头。 `limited_public_excerpt` 仅准入官方页面的研究短引文。字幕和音视频需记录允许处理的依据。媒体导入返回 asset ID，可提交给离线转写脚本。

## 离线转写

单独建 uv 环境并安装 `asr-requirements.txt`。使用 MLX 社区固定修订版，下载其配置与权重后，给脚本传入本地模型目录。可设置 `HF_HUB_OFFLINE=1`。

```bash
uv venv --python 3.12 "$taffy_data/asr-venv"
uv pip install --python "$taffy_data/asr-venv/bin/python" -r research/taffy/asr-requirements.txt
"$taffy_data/asr-venv/bin/python" research/taffy/scripts/local_asr.py \
  --private-dir "$taffy_data" --asset-id "$taffy_media_id" \
  --model /path/to/local-model --run T33-small-0000 --start 0 --duration 1800 --use-hotwords
```

输出位于私有 `l1/asr/`，含时间戳、ASR 分数、性能指标和源音视频摘要。导入 `collect --kind asr` 时核验媒体 ID、来源、媒体 SHA-256 及实际解码时间窗，继承媒体的使用权限和合成标记。剪下的媒体或字幕用 `collect --source-offset-ms` 声明片段在对应来源内的起点，旧完整素材沿用默认 0。同场其他剪辑若使用不同计时起点，用来源 `session_offset_ms` 对齐原场。每次使用新编号保留初始结果。缺少媒体绑定的旧 ASR JSON 继续作为原始记录保存，重新运行离线转写后方可进入候选。

拟定标注时逐段从 L1 复制 `id`，核对身份、语境、台词和节目形态。 `basis` 记录证据，如 `public_text: first-party post` 或“对照授权录播听校”。示例字段为 `status`、`speaker`、`persona_form`（可覆盖来源的 mixed/unknown）、`verified_transcript`、`reviewer`、`basis`、`context`、`trigger`、`scene`、`energy_level`、`emotion`、`topics`、`annotation_status`。并列的 ASR 保留为候选。同场同轴的重叠内容只能选择一版，通过 `status: superseded`、`superseded_by: <采用条目 ID>`、校对人和校对依据保留取舍。仍重叠的已校对版本会使构建失败，连续相接的片段可以共同采用。源资料、候选和最终校对各自保留，读弹幕、嘉宾、身份或形态存疑及合成控制排除在真人风格统计之外。

## 划分与验证

同一原场直播的各段、搬运、剪辑与重复转写统一 `session_id`。以固定种子 SHA-256 排序，首次分配约 70/15/15，少量时至少为可行的三个集合各留来源。新增场次填补比例差，已有清单的划分保持不动。不能确认原场的素材记录在索引里，待核实后才参与口语评估。匿名索引可以分享，独立评估正文仅用于比较阶段。已有短文本留出集是流程验证，口语评估集待取得合格的真实录音。

`build` 生成 `analysis/development-statistics.jsonl`，只从开发集的已校对记录计算所有指标。Hugging Face 审计通过 `hf_voice_audit.py --parquet <已授权下载的本地分片> --private-dir <新的私有目录>` 运行，随后 `compare_hf_asr.py --private-dir <私有目录> --model <本地模型目录> --tag <本次名称> --hotwords` 生成原始识别及字幕差异。使用 `--window W002` 等参数定向复核。分析出口只有时长、字符、差异和时间边界统计，发布者文本存放在单独待校队列。

```bash
uv run pytest -q tests research/taffy/tests
```
