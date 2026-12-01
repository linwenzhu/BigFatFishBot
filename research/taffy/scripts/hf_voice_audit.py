"""Audit a local Ace-Taffy-voice Parquet shard and prepare private listening windows."""

import argparse
import hashlib
import io
import json
import math
import wave
from collections import Counter, defaultdict, deque
from pathlib import Path

from taffy_corpus import asset_digest, private_root, save_rows, summarize

HF_DATASET_URL = "https://huggingface.co/datasets/KYOU-0/Ace-Taffy-voice"
HF_REVISION = "48623d4de7338a82a83bd9c76a9a4ee193aadb3f"
HF_TRAIN_SHA256 = "b14e49c2d05a435868250249e28aa9766315de5ed92c1a4fd3802b7ab63a1d8c"
WINDOW_MS = 120_000
SAMPLE_RATE = 16_000


def read_clips(path: Path):
    from pyarrow.parquet import ParquetFile

    source = ParquetFile(path)
    for batch in source.iter_batches(batch_size=64):
        for row in batch.to_pylist():
            start = round(row["start_time"] * 1000)
            end = round(row["end_time"] * 1000)
            original_seconds = row["duration"]
            if (
                not 0 <= start < end
                or not math.isfinite(original_seconds)
                or abs(end - start - round(original_seconds * 1000)) > 2
            ):
                raise ValueError("invalid publisher source timestamp")
            payload = row["audio"]["bytes"]
            with wave.open(io.BytesIO(payload)) as audio:
                if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (
                    1,
                    2,
                    SAMPLE_RATE,
                ):
                    raise ValueError("expected 16 kHz mono 16-bit PCM in the pinned shard")
                samples = audio.readframes(audio.getnframes())
            if not samples:
                raise ValueError("empty decoded clip")
            yield (
                {
                    "source_id": row["source_id"],
                    "segment_id": row["segment_id"],
                    "audio_file": row["audio_file"],
                    "language": row["language"],
                    "start_ms": start,
                    "end_ms": end,
                    "transcription": row["transcription"],
                    "speaker": "unknown",
                    "persona_form": "unknown",
                    "verification_status": "publisher_transcription_only",
                    "audio_sha256": hashlib.sha256(payload).hexdigest(),
                    "decoded_frames": len(samples) // 2,
                },
                samples,
            )


def group_windows(clips):
    current = []
    for row, samples in sorted(clips, key=lambda clip: clip[0]["start_ms"]):
        if current and (
            row["end_ms"] - current[0][0]["start_ms"] > WINDOW_MS
            or row["start_ms"] - current[-1][0]["end_ms"] > 15_000
        ):
            yield current
            current = []
        current.append((row, samples))
    if current:
        yield current


def select_windows(sessions, target_frames):
    queues = [deque(group_windows(clips)) for _, clips in sorted(sessions.items())]
    remaining = target_frames
    while remaining > 0 and queues:
        for queue in queues:
            window = queue.popleft()
            yield window
            remaining -= sum(row["decoded_frames"] for row, _ in window)
            if remaining <= 0:
                return
        queues = [queue for queue in queues if queue]


def write_window(directory: Path, clips, identifier: str):
    start = clips[0][0]["start_ms"]
    end = max(row["end_ms"] for row, _ in clips)
    audio_path = directory / (identifier + ".wav")
    timeline = bytearray((end - start) * 16 * 2)
    previous_end = decoded = 0
    cues = []
    for row, samples in clips:
        left = (row["start_ms"] - start) * 16
        right = min(left + row["decoded_frames"], (row["end_ms"] - start) * 16)
        kept_start = max(previous_end, left)
        if right > kept_start:
            timeline[kept_start * 2 : right * 2] = samples[
                (kept_start - left) * 2 : (right - left) * 2
            ]
            decoded += right - kept_start
            previous_end = right
            cues.append(row["segment_id"])
    with wave.open(str(audio_path), "wb") as track:
        track.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        track.writeframes(timeline)
    audio_path.chmod(0o600)
    return {
        "id": identifier,
        "hf_source_id": clips[0][0]["source_id"],
        "start_ms": start,
        "end_ms": end,
        "audible_source_seconds": decoded / SAMPLE_RATE,
        "padding_seconds": round((end - start) / 1000 - decoded / SAMPLE_RATE, 3),
        "sha256": asset_digest(audio_path),
        "audio_path": audio_path.name,
        "segment_ids": cues,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parquet", type=Path, required=True)
    parser.add_argument("--private-dir", type=Path, required=True)
    parser.add_argument("--sample-seconds", type=int, default=1850)
    args = parser.parse_args()
    if args.sample_seconds < 0 or asset_digest(args.parquet) != HF_TRAIN_SHA256:
        raise ValueError(
            "expected the exact pinned public train shard and a nonnegative sample length"
        )
    root = private_root(args.private_dir)
    windows = root / "hf-windows"
    windows.mkdir(mode=0o700, exist_ok=False)
    sessions, candidates = defaultdict(list), []
    seen_segments, seen_audio = set(), set()
    duplicates = 0
    for row, audio in read_clips(args.parquet):
        key = (row["source_id"], row["segment_id"])
        if key in seen_segments:
            raise ValueError("duplicate publisher segment identity")
        seen_segments.add(key)
        candidates.append(row)
        if row["audio_sha256"] in seen_audio:
            duplicates += 1
            continue
        seen_audio.add(row["audio_sha256"])
        sessions[row["source_id"]].append((row, audio))

    sample = [
        write_window(windows, clips, f"W{number:03d}")
        for number, clips in enumerate(
            select_windows(sessions, args.sample_seconds * SAMPLE_RATE), 1
        )
    ]
    save_rows(root / "hf-reference-rows.jsonl", candidates)
    save_rows(root / "hf-listening-index.jsonl", sample)
    save_rows(
        root / "hf-source-inventory.jsonl",
        (
            {
                "hf_source_id": identifier,
                "source_id": f"HF{number:02d}",
                "session_id": f"bilibili-22603245-{identifier.replace('-', '').replace('_', '-')}",
                "source_url": f"{HF_DATASET_URL}/tree/{HF_REVISION}",
                "title": f"Ace-Taffy-voice source {identifier}",
                "platform": "huggingface",
                "publisher": "KYOU-0",
                "source_type": "third_party_recording",
                "source_grade": "B",
                "persona_form": "unknown",
                "publish_date": identifier[:10],
                "duration": None,
                "selected_ranges": [],
                "accessibility": "downloaded public train shard",
                "usage_rights": "user_authorized",
                "processing_status": "audio_acquired",
                "priority": "P0",
            }
            for number, identifier in enumerate(sorted(sessions), 1)
        ),
    )
    label_statistics = summarize(
        [
            {
                "verified_transcript": row["transcription"],
                "session_id": row["source_id"],
                "medium": "speech",
                "start_ms": row["start_ms"],
                "end_ms": row["end_ms"],
            }
            for row in candidates
        ]
    )
    save_rows(
        root / "hf-publisher-label-statistics.jsonl",
        [
            {
                "scope": "unreviewed publisher captions from the development candidate session",
                **label_statistics,
            }
        ],
    )
    overlap_count = 0
    for clips in sessions.values():
        last_end = 0
        for row, _ in sorted(clips, key=lambda item: item[0]["start_ms"]):
            overlap_count += row["start_ms"] < last_end
            last_end = max(row["end_ms"], last_end)
    summary = {
        "dataset": HF_DATASET_URL,
        "revision": HF_REVISION,
        "train_sha256": HF_TRAIN_SHA256,
        "publisher_rows": len(candidates),
        "decoded_audio_rows": len(candidates),
        "publisher_transcripts_nonempty": sum(
            bool(row["transcription"].strip()) for row in candidates
        ),
        "publisher_nonspace_characters": sum(
            not char.isspace() for row in candidates for char in row["transcription"]
        ),
        "languages": dict(Counter(row["language"] for row in candidates)),
        "exact_duplicate_audio_rows": duplicates,
        "overlapping_publisher_time_rows": overlap_count,
        "max_wav_vs_timestamp_delta_frames": max(
            abs(row["decoded_frames"] - (row["end_ms"] - row["start_ms"]) * 16)
            for row in candidates
        ),
        "decoded_seconds_before_overlap_removal": round(
            sum(row["decoded_frames"] for row in candidates) / SAMPLE_RATE, 3
        ),
        "sessions": {
            identifier: {
                "distinct_audio_clips": len(items),
                "decoded_seconds_before_overlap_removal": round(
                    sum(row["decoded_frames"] for row, _ in items) / SAMPLE_RATE, 3
                ),
                "first_start_ms": min(row["start_ms"] for row, _ in items),
                "last_end_ms": max(row["end_ms"] for row, _ in items),
            }
            for identifier, items in sorted(sessions.items())
        },
        "sample_windows": len(sample),
        "sample_decoded_source_seconds": round(
            sum(row["audible_source_seconds"] for row in sample), 3
        ),
        "sample_padding_seconds": round(sum(row["padding_seconds"] for row in sample), 3),
        "sample_sessions": len({row["hf_source_id"] for row in sample}),
        "independently_listened_rows": 0,
    }
    save_rows(root / "hf-audit-statistics.jsonl", [summary])
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
