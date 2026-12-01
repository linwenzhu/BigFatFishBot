"""Run an offline MLX benchmark on invented Mandarin, never streamer material."""

import argparse
import json
import os
import re
import subprocess
import unicodedata
import wave
from pathlib import Path

from local_asr import transcribe
from taffy_corpus import ROOT, private_root

PHRASES = [
    "每次说到游标卡尺，我都要先检查量程。",
    "这句是为了测试永雏塔菲和雏草姬这些名字。",
    "杀戮尖塔的种子没有记下来，糟糕。",
    "啊？原来反过来才会赢，是这样啊。",
    "莫小燃是测试词，菲球是另一个测试词。",
    "你说把这个小盒子做成时光机？让我先看看。",
    "喵。今天只测语气词喵，接下来要停一停。",
    "同一个声音先念快一点，下一句念慢一点。",
    "空洞骑士的地图有很多岔路，也有隐藏房间。",
    "刚才那条是弹幕，这一条才是主播回答。",
    "小菲、大菲、棉花糖，这几个词都念一遍。",
    "好了，测试到这里，谢谢你听完。",
]
TERMS = [
    "永雏塔菲",
    "雏草姬",
    "莫小燃",
    "游标卡尺",
    "杀戮尖塔",
    "菲球",
    "空洞骑士",
    "小菲",
    "大菲",
    "棉花糖",
]


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\W_]", "", text).casefold()


def edit_distance(reference: str, predicted: str) -> int:
    costs = list(range(len(predicted) + 1))
    for i, a in enumerate(reference, start=1):
        previous = costs
        costs = [i]
        for j, b in enumerate(predicted, start=1):
            costs.append(min(costs[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
    return costs[-1]


def make_control(directory: Path, voice: str):
    import imageio_ffmpeg

    track = directory / "control.wav"
    reference = []
    cursor = 0
    with wave.open(str(track), "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        for index, text in enumerate(PHRASES):
            aiff = directory / f"control-{index}.aiff"
            subprocess.run(
                ["say", "-v", voice, "-r", str(148 + index % 3 * 22), "-o", str(aiff), text],
                check=True,
            )
            pcm = subprocess.run(
                [
                    imageio_ffmpeg.get_ffmpeg_exe(),
                    "-nostdin",
                    "-i",
                    str(aiff),
                    "-v",
                    "error",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-f",
                    "s16le",
                    "-",
                ],
                check=True,
                capture_output=True,
            ).stdout
            if not pcm:
                raise ValueError("macOS voice invocation produced no samples")
            output.writeframes(pcm)
            end = cursor + len(pcm) // 2
            reference.append({"start": cursor / 16000, "end": end / 16000, "text": text})
            output.writeframes(b"\0" * 32000)
            cursor = end + 16000
    return track, reference


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-dir", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--voice", default="Tingting")
    parser.add_argument("--hotwords", action="store_true")
    args = parser.parse_args()
    root = private_root(args.private_dir)
    model = args.model.resolve(strict=True)
    if not (model / "config.json").is_file():
        raise ValueError("expect a local MLX Whisper model")
    directory = root / (f"{model.name}-" + ("hotwords" if args.hotwords else "plain"))
    directory.mkdir(mode=0o700, exist_ok=False)
    track, reference = make_control(directory, args.voice)
    result = transcribe(
        track, model, 0, None, ROOT / "sources/hotwords.txt" if args.hotwords else None
    )
    original = "".join(row["text"] for row in reference)
    raw = result["text"]
    errors = edit_distance(normalized(original), normalized(raw))
    # Only compute edge deviations when the decoded cue has a one-to-one overlap.
    errors_seconds = []
    for expected in reference:
        covering = [
            item
            for item in result["segments"]
            if min(item["end"], expected["end"]) > max(item["start"], expected["start"])
        ]
        if len(covering) == 1:
            cue = covering[0]
            cross = sum(
                min(cue["end"], ref["end"]) > max(cue["start"], ref["start"]) for ref in reference
            )
            if cross == 1:
                errors_seconds.append(
                    [round(abs(expected[field] - cue[field]), 3) for field in ("start", "end")]
                )
    summary = result["metrics"] | {
        "model": model.name,
        "hotwords": args.hotwords,
        "reference_characters": len(normalized(original)),
        "edit_errors": errors,
        "terms_correct": sum(term in raw for term in TERMS),
        "terms_total": len(TERMS),
        "reference_meow": original.count("喵"),
        "predicted_meow": raw.count("喵"),
        "reference_cues": len(reference),
        "predicted_cues": len(result["segments"]),
        "one_to_one_timing_errors_seconds": errors_seconds,
        "source_type": "synthetic_control",
    }
    report = {"summary": summary, "reference": reference, "raw": result}
    with open(
        directory / "result.json", "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
    ) as file:
        json.dump(report, file, ensure_ascii=False, allow_nan=False)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
