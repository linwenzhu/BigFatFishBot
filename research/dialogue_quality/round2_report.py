"""Prepare D11 round-two blind material and report behavior-independent runtime metrics."""

import argparse
import json
import random
import sqlite3
from collections import Counter
from pathlib import Path
from statistics import mean, median

from .cases import load_cases
from .experiment import ABLATIONS, LANES
from .ratings import Rating, dump

DATA = ("legacy", "sillytavern", "maibot", "spark-hybrid")


def file_rows(path: Path):
    with path.open(encoding="utf-8") as file:
        if path.suffix == ".jsonl":
            return [json.loads(line) for line in file if line.strip()]
        return json.load(file)["records"]


def blind(directory: Path, *, seed: int = 19, replayed: bool = False) -> tuple[list, dict, dict]:
    engine_rows = {}
    for engine in DATA:
        suffix = "jsonl" if engine == "maibot" else "json"
        name = "maibot-delivery-v2" if engine == "maibot" and replayed else engine
        for item in file_rows(directory / f"{name}.{suffix}"):
            key = (item["case_id"], engine)
            if key in engine_rows:
                raise ValueError(f"Duplicate experiment result: {key}")
            if item["status"] not in {"failed", "real_model", "real_model_replayed_delivery"}:
                raise ValueError("Offline or missing provenance")
            engine_rows[key] = item
    cases = load_cases("screening")
    if engine_rows.keys() != {(case.id, engine) for case in cases for engine in DATA}:
        raise ValueError("Screening matrix is incomplete")
    rng = random.Random(seed)
    sheets, mapping = [], {}
    reliable = {engine: Counter() for engine in DATA}
    for case in cases:
        order = list(DATA)
        rng.shuffle(order)
        choices = []
        for index, engine in enumerate(order, 1):
            code = f"{case.id}-reply-{index}"
            item = engine_rows[case.id, engine]
            ok = item["status"] != "failed" and bool(item.get("reply"))
            mapping[code] = {"engine": engine, "role": case.role, "available": ok}
            choices.append(
                {
                    "code": code,
                    "status": "delivered" if ok else "failed",
                    "reply": item["reply"] if ok else None,
                }
            )
            reliable[engine]["delivered" if ok else "failed"] += 1
        sheets.append(case.model_dump() | {"responses": choices})
    return sheets, mapping, reliable


def markdown_blind(sheet: list[dict], output: Path) -> None:
    with output.open("x", encoding="utf-8") as file:
        file.write("# D11 真实回复盲评\n\n")
        file.write(
            "每题四个匿名回复。对已送达回复按社交、关系、人格、修复、自然度、实用打 0–4 分。"
            "失败单列，不对错误提示评分。\n"
        )
        for scene in sheet:
            file.write(f"\n## {scene['id']} · {scene['role']}\n\n")
            for user, assistant in scene["history"]:
                file.write(f"- 用户：{user}\n- 角色：{assistant}\n")
            file.write(f"\n当轮用户：{scene['user']}\n\n观察目标：{scene['goal']}\n")
            for row in scene["responses"]:
                file.write(f"\n### {row['code']}\n\n")
                if row["status"] == "failed":
                    file.write("生成失败。\n")
                else:
                    file.write("\n".join("> " + line for line in row["reply"].splitlines()) + "\n")


def percentile(values, fraction):
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * fraction))] if values else None


def runtime(path: Path, *, ablations: bool = False) -> dict:
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        groups = {}
        for engine in ABLATIONS if ablations else LANES:
            rows = db.execute(
                "SELECT * FROM calls WHERE engine=? ORDER BY id", (engine,)
            ).fetchall()
            timings = [row["elapsed_ms"] for row in rows if row["elapsed_ms"] is not None]
            groups[engine] = {
                "requests": len(rows),
                "statuses": dict(Counter(row["status"] for row in rows)),
                "summed_prompt_tokens": sum(row["prompt"] or 0 for row in rows),
                "summed_completion_tokens": sum(row["output"] or 0 for row in rows),
                "summed_cached_input_tokens": sum(row["cached"] or 0 for row in rows),
                "estimated_cost_micros": sum(row["cost"] or 0 for row in rows),
                "unsettled_micros": sum(row["cost_cap"] for row in rows if row["cost"] is None),
                "same_request_retries": sum(bool(row["retry"]) for row in rows),
                "provider_p50_ms": median(timings) if timings else None,
                "provider_p95_ms": percentile(timings, 0.95),
            }
    return groups


def paired_statistics(mapping: dict, reviewers: list[dict[str, Rating]]) -> dict:
    if not reviewers:
        raise ValueError("At least one independent score sheet is required")
    expected = {code for code, value in mapping.items() if value["available"]}
    if not expected:
        raise ValueError("No delivered replies to score")
    if any(row.keys() != expected for row in reviewers):
        raise ValueError("Reviewers must score exactly the delivered replies")
    score = {code: [reviewer[code].weighted() for reviewer in reviewers] for code in expected}
    disagreement = {
        "reviewers": len(reviewers),
        "mean_score_range": round(mean(max(v) - min(v) for v in score.values()), 4),
        "severe_flag_disagreements": sum(
            len({"severe" in reviewer[code].flags for reviewer in reviewers}) > 1
            for code in expected
        ),
    }
    cells = {
        (code.split("-reply-")[0], meta["role"], meta["engine"]): code
        for code, meta in mapping.items()
    }
    results = {}
    for role in ("all", "vera", "taffy"):
        case_roles = sorted({(case, name) for case, name, _ in cells if role in ("all", name)})
        results[role] = {}
        for engine in DATA:
            if engine == "legacy":
                continue
            differences = []
            severe = Counter()
            failed_pairs = 0
            for case, name in case_roles:
                left, right = cells[case, name, "legacy"], cells[case, name, engine]
                if left not in score or right not in score:
                    failed_pairs += 1
                    continue
                differences.append(round(mean(score[right]) - mean(score[left]), 10))
                for reviewer in reviewers:
                    severe["legacy"] += "severe" in reviewer[left].flags
                    severe["candidate"] += "severe" in reviewer[right].flags
            if differences:
                rng = random.Random(11)
                boot = [mean(rng.choices(differences, k=len(differences))) for _ in range(2000)]
                interval = [round(percentile(boot, p), 4) for p in (0.025, 0.975)]
            else:
                interval = None
            wins = sum(value > 0 for value in differences)
            losses = sum(value < 0 for value in differences)
            results[role][engine] = {
                "pairs_scored": len(differences),
                "failed_pairs": failed_pairs,
                "wins": wins,
                "ties": len(differences) - wins - losses,
                "losses": losses,
                "win_rate_excluding_ties": round(wins / (wins + losses), 4)
                if wins + losses
                else None,
                "weighted_delta": round(mean(differences), 4) if differences else None,
                "bootstrap_case_95pct": interval,
                "severe_rates": {
                    key: round(severe[key] / (len(reviewers) * len(differences)), 4)
                    if differences
                    else None
                    for key in ("legacy", "candidate")
                },
            }
    return {"reviewer_disagreement": disagreement, "by_role": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--runtime-only", action="store_true")
    parser.add_argument("--ablations", action="store_true")
    parser.add_argument("--ratings", action="append", type=Path)
    parser.add_argument("--replayed", action="store_true")
    args = parser.parse_args()
    directory = args.directory
    suffix = "-v2" if args.replayed else ""
    if args.ratings:
        mapping = json.loads((directory / f"blind-key{suffix}.json").read_bytes())
        ratings = [
            {
                code: Rating.model_validate(value)
                for code, value in json.loads(path.read_bytes()).items()
            }
            for path in args.ratings
        ]
        dump(directory / "human-comparison.json", paired_statistics(mapping, ratings))
        return
    usage = runtime(directory / "model-ledger.sqlite3", ablations=args.ablations)
    if args.runtime_only or args.ablations:
        print(json.dumps(usage, ensure_ascii=False, indent=2))
        return
    sheet, mapping, reliable = blind(directory, replayed=args.replayed)
    dump(directory / f"blind-sheet{suffix}.json", sheet)
    markdown_blind(sheet, directory / f"blind-sheet{suffix}.md")
    dump(directory / f"blind-key{suffix}.json", mapping)
    dump(directory / f"runtime-report{suffix}.json", {"usage": usage, "delivery": reliable})


if __name__ == "__main__":
    main()
