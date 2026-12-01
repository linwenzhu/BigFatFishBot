"""Re-transcribe private HF audio windows and compare with publisher captions locally."""

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

from benchmark_asr import TERMS, edit_distance, normalized
from hf_voice_audit import HF_DATASET_URL, HF_REVISION
from local_asr import transcribe_asset
from taffy_corpus import ROOT, asset_digest, private_root, read_rows, register_asset, save_rows


def compare(reference: list[dict], output: dict, convert=lambda text: text) -> dict:
    expected = "".join(row["transcription"] for row in reference)
    actual = output["text"]
    ref, predicted = normalized(convert(expected)), normalized(convert(actual))
    ref_terms = {term: ref.count(normalized(term)) for term in TERMS if normalized(term) in ref}
    term_hits = sum(
        min(count, predicted.count(normalized(term))) for term, count in ref_terms.items()
    )
    boundaries = []
    for segment in output["segments"]:
        start, end = round(segment["start"] * 1000), round(segment["end"] * 1000)
        covering = [
            item for item in reference if min(end, item["end_ms"]) > max(start, item["start_ms"])
        ]
        if len(covering) == 1:
            candidate = covering[0]
            overlap = min(end, candidate["end_ms"]) - max(start, candidate["start_ms"])
            if 2 * overlap >= max(end - start, candidate["end_ms"] - candidate["start_ms"]):
                boundaries.append(
                    (
                        candidate["segment_id"],
                        abs(start - candidate["start_ms"]),
                        abs(end - candidate["end_ms"]),
                    )
                )
    counts = Counter(identifier for identifier, _, _ in boundaries)
    unique_boundaries = [
        (start, end) for identifier, start, end in boundaries if counts[identifier] == 1
    ]
    return {
        "publisher_chars": len(ref),
        "asr_chars": len(predicted),
        "edit_distance": edit_distance(ref, predicted),
        "publisher_terms": sum(ref_terms.values()),
        "matched_terms": term_hits,
        "publisher_meow": ref.count("喵"),
        "asr_meow": predicted.count("喵"),
        "publisher_segments": len(reference),
        "asr_segments": len(output["segments"]),
        "timing_pairs": len(unique_boundaries),
        "absolute_start_delta_ms": sum(start for start, _ in unique_boundaries),
        "absolute_end_delta_ms": sum(end for _, end in unique_boundaries),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-dir", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--model", type=Path)
    mode.add_argument("--reuse-run")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--hotwords", action="store_true")
    parser.add_argument("--window", action="append", default=[])
    args = parser.parse_args()
    if (
        not re.fullmatch(r"[a-z0-9_-]+", args.tag)
        or (args.reuse_run and not re.fullmatch(r"[a-z0-9_-]+", args.reuse_run))
        or (args.model and not (args.model / "config.json").is_file())
    ):
        raise ValueError("choose a short local run tag and a local model snapshot")
    from opencc import OpenCC

    canonical = OpenCC("t2s").convert
    root = private_root(args.private_dir)
    windows = read_rows(root / "hf-listening-index.jsonl")
    if set(args.window) - {window["id"] for window in windows}:
        raise ValueError("unknown listening window")
    inventory = {row["hf_source_id"]: row for row in read_rows(root / "hf-source-inventory.jsonl")}
    reference = {
        (row["source_id"], row["segment_id"]): row
        for row in read_rows(root / "hf-reference-rows.jsonl")
    }
    run_dir = root / "hf-runs" / args.tag
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    evidence = (
        f"Author-approved local-only research; dataset revision {HF_REVISION}: {HF_DATASET_URL}"
    )
    hotwords = ROOT / "sources/hotwords.txt" if args.hotwords else None
    per_window = []
    run_provenance = None
    for window in windows:
        identifier = window["id"]
        if args.window and identifier not in args.window:
            continue
        publisher_source = window["hf_source_id"]
        path = root / "hf-windows" / window["audio_path"]
        if asset_digest(path) != window["sha256"]:
            raise ValueError("listening window checksum changed")
        source = inventory[publisher_source]
        parent = register_asset(
            root,
            source,
            path,
            "media",
            "user_authorized",
            evidence,
            source_offset_ms=window["start_ms"],
        )
        if args.model:
            result = transcribe_asset(
                root,
                parent,
                args.model,
                0,
                (window["end_ms"] - window["start_ms"]) / 1000,
                hotwords,
            )
            json_path = run_dir / (identifier + ".json")
            with open(
                json_path, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)
            ) as handle:
                json.dump(result, handle, ensure_ascii=False, allow_nan=False)
        else:
            json_path = root / "hf-runs" / args.reuse_run / (identifier + ".json")
            result = json.loads(json_path.read_text(encoding="utf-8"))
        provenance = result["provenance"]
        if provenance["media_asset_id"] != parent["asset_id"]:
            raise ValueError("saved result was recorded against a different listening window")
        run_provenance = provenance
        register_asset(root, source, json_path, "asr", "user_authorized", evidence)
        captions = [reference[publisher_source, segment_id] for segment_id in window["segment_ids"]]
        metrics = compare(captions, result, canonical) | {
            "unconverted_edit_distance": compare(captions, result)["edit_distance"],
            "window": identifier,
            "session": publisher_source,
            "decoded_source_seconds": window["audible_source_seconds"],
            "asr_seconds": result["metrics"]["asr_seconds"],
        }
        per_window.append(metrics)
        print(json.dumps(metrics), flush=True)
    save_rows(run_dir / "comparison.jsonl", per_window)
    totals = defaultdict(float)
    for row in per_window:
        for key, value in row.items():
            if key not in {"window", "session"}:
                totals[key] += value
    summary = {key: round(value, 3) for key, value in totals.items()} | {
        "windows": len(per_window),
        "model_snapshot": run_provenance["model"],
        "hotwords": run_provenance["hotwords"],
        "han_normalization": "OpenCC t2s",
    }
    save_rows(run_dir / "summary.jsonl", [summary])
    print(json.dumps(summary), flush=True)


if __name__ == "__main__":
    main()
