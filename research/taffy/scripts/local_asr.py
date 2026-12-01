"""Transcribe a rights-checked local media asset into a private MLX JSON file."""

import argparse
import json
import math
import os
import resource
import subprocess
import time
from pathlib import Path

from taffy_corpus import ROOT, asset_digest, private_root, read_rows


def transcribe(
    path: Path, model: Path, start: float, duration: float | None, hotwords: Path | None
):
    import imageio_ffmpeg
    import mlx.core as mx
    import mlx_whisper
    import numpy as np

    command = [
        imageio_ffmpeg.get_ffmpeg_exe(),
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-ss",
        str(start),
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
    ]
    if duration is not None:
        command.extend(["-t", str(duration)])
    command.extend(["-acodec", "pcm_s16le", "-f", "s16le", "-"])
    start_time = time.perf_counter()
    samples = subprocess.run(command, capture_output=True, check=True).stdout
    elapsed_decode = time.perf_counter() - start_time
    if not samples:
        raise ValueError("no decoded audio")
    audio = np.frombuffer(samples, dtype="<i2").astype(np.float32) / 32768.0
    prompt = None
    if hotwords:
        prompt = "、".join(
            line.strip() for line in hotwords.read_text().splitlines() if line.strip()
        )
    start_time = time.perf_counter()
    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=str(model),
        language="zh",
        initial_prompt=prompt,
        condition_on_previous_text=False,
        verbose=None,
    )
    elapsed_asr = time.perf_counter() - start_time
    for segment in result["segments"]:
        for field in ("start", "end"):
            segment[field] = round(segment[field] + start, 3)
    audio_seconds = len(audio) / 16000
    result["metrics"] = {
        "audio_seconds": round(audio_seconds, 3),
        "decode_seconds": round(elapsed_decode, 3),
        "asr_seconds": round(elapsed_asr, 3),
        "rtf": round(elapsed_asr / audio_seconds, 4),
        "rss_max_native": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "mlx_peak_bytes": mx.get_peak_memory(),
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-dir", type=Path, required=True)
    parser.add_argument("--asset-id", required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--duration", type=float, default=1800)
    parser.add_argument("--use-hotwords", action="store_true")
    args = parser.parse_args()
    if not math.isfinite(args.start) or args.start < 0 or not 0 < args.duration <= 1800:
        raise ValueError("choose a valid local audio window, at most 1800 seconds per item")
    root = private_root(args.private_dir)
    if not args.run or not all(ch.isalnum() or ch in "-_" for ch in args.run):
        raise ValueError("invalid run name")
    assets = read_rows(root / "l0/assets.jsonl")
    asset = next((item for item in assets if item["asset_id"] == args.asset_id), None)
    if not asset or asset["kind"] != "media":
        raise ValueError("register the permitted source material as a local media asset first")
    media = (root / asset["path"]).resolve()
    if not media.is_relative_to(root / "l0/files") or asset_digest(media) != asset["sha256"]:
        raise ValueError("media asset path or hash mismatch")
    model = args.model.resolve(strict=True)
    if not model.is_dir() or not (model / "config.json").is_file():
        raise ValueError("use a local MLX Whisper model directory")
    directory = root / "l1" / "asr"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    output = directory / (args.run + ".json")
    if output.exists():
        raise ValueError("choose a new run name to preserve original transcripts")
    result = transcribe(
        media,
        model,
        args.start,
        args.duration,
        ROOT / "sources/hotwords.txt" if args.use_hotwords else None,
    )
    result["provenance"] = {
        "media_asset_id": asset["asset_id"],
        "source_id": asset["source_id"],
        "model": model.name,
        "model_config_sha256": asset_digest(model / "config.json"),
        "language": "zh",
        "start_seconds": args.start,
        "hotwords": args.use_hotwords,
    }
    with open(
        output, "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)
    ) as handle:
        json.dump(result, handle, ensure_ascii=False, allow_nan=False)
    print(json.dumps({"segments": len(result["segments"]), **result["metrics"]}))


if __name__ == "__main__":
    main()
