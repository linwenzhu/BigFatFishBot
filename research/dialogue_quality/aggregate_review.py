"""Prepare anonymized D11 aggregate-score cards and import completed Excel forms."""

import argparse
import json
import secrets
from pathlib import Path
from statistics import mean

from openpyxl import load_workbook

from .cases import load_cases, long_cases
from .ratings import dump
from .review_analyze import wilson95
from .round2_report import file_rows

ENGINES = ("legacy", "sillytavern")
SCHEMA = "d11-composite-0-4-v1"
HEADERS = ("匿名编号", "人格", "聊天上下文", "候选回复", "综合分 0–4", "严重失误", "备注")


def prepare(runs: Path, output: Path, key: Path) -> None:
    rows, mapping = [], {}
    rng = secrets.SystemRandom()

    def add(cohort, fixtures, files, rolling=False):
        pairs = {e: {item["case_id"]: item for item in file_rows(files[e])} for e in ENGINES}
        history = {e: [] for e in ENGINES}
        expected = {case.id for case in fixtures}
        if any(set(per_engine) != expected for per_engine in pairs.values()):
            raise ValueError("Incomplete experiment matrix")
        for case in fixtures:
            ordered = list(ENGINES)
            rng.shuffle(ordered)
            for number, engine in enumerate(ordered, 1):
                result = pairs[engine][case.id]
                reply = result["reply"]
                valid = result["status"] == "real_model" and bool(reply.strip())
                code = f"{cohort}-{case.id}-R{number}"
                previous = history[engine] if rolling else case.history
                context = "\n".join(
                    f"你：{question}\n角色：{answer}" for question, answer in previous
                )
                context = "\n".join(filter(None, (context, f"你：{case.user}")))
                rows.append(
                    [
                        code,
                        "VERA" if case.role == "vera" else "TAFFY",
                        context,
                        reply if valid else "本轮生成失败",
                        None,
                        None,
                        None,
                    ]
                )
                if rolling and valid:
                    history[engine].append((case.user, reply))
                mapping[code] = {
                    "case": f"{cohort}/{case.id}",
                    "role": case.role,
                    "engine": engine,
                    "cohort": cohort,
                    "valid": valid,
                }

    add(
        "H",
        load_cases("holdout"),
        {engine: runs / "holdout" / f"{engine}.json" for engine in ENGINES},
    )
    groups = {group for group, _ in long_cases(fixed=True)}
    for cohort, folder, mode in (("F", "long-fixed", True), ("R", "long-screen", False)):
        for group, fixtures in long_cases(fixed=mode):
            if group in groups:
                add(
                    cohort,
                    fixtures,
                    {engine: runs / folder / f"{engine}-{group}.json" for engine in ENGINES},
                    rolling=not mode,
                )
    identity = secrets.token_hex(12)
    dump(output, {"id": identity, "headings": HEADERS, "rows": rows})
    dump(key, {"id": identity, "schema": SCHEMA, "mapping": mapping})


def read_ratings(path: Path, key: dict) -> dict:
    wb = load_workbook(path, read_only=True, data_only=False)
    try:
        sheet = wb["综合评分"]
        if sheet["B6"].value != key["id"] or key["schema"] != SCHEMA:
            raise ValueError("Workbook does not match this composite-score review")
        if tuple(sheet.cell(7, column).value for column in range(2, 9)) != HEADERS:
            raise ValueError("Review columns have changed")
        ratings = {}
        for cells in sheet.iter_rows(min_row=8, min_col=2, max_col=8):
            code, _, _, _, score, severe, notes = (cell.value for cell in cells)
            if not code and all(cell.value is None for cell in cells):
                continue
            if code not in key["mapping"] or code in ratings:
                raise ValueError("Unknown or duplicate anonymous reply ID")
            if any(cell.data_type == "f" for cell in cells[4:]):
                raise ValueError("Review cells must contain literal values")
            if score is not None and (type(score) is not int or not 0 <= score <= 4):
                raise ValueError(f"Invalid score at {code}")
            if severe not in (None, "", "是", "否"):
                raise ValueError(f"Invalid severe flag at {code}")
            if notes is not None and (not isinstance(notes, str) or len(notes) > 4000):
                raise ValueError(f"Invalid notes at {code}")
            if not key["mapping"][code]["valid"] and (score is not None or severe or notes):
                raise ValueError(f"Failed reply cannot be rated at {code}")
            ratings[code] = {"score": score, "severe": severe or None, "notes": notes}
        if ratings.keys() != key["mapping"].keys():
            raise ValueError("Workbook is missing anonymous replies")
        return ratings
    finally:
        wb.close()


def summarize(key: dict, ratings: dict, arms=ENGINES) -> dict:
    result = {}
    scopes = {"all", *(item["cohort"] for item in key["mapping"].values())}
    for cohort in sorted(scopes):
        result[cohort] = {}
        for role in ("all", "vera", "taffy"):
            pairs = {}
            for code, row in key["mapping"].items():
                if role not in ("all", row["role"]) or cohort not in ("all", row["cohort"]):
                    continue
                pairs.setdefault(row["case"], {})[row["engine"]] = (row["valid"], ratings[code])
            difference = []
            totals = {}
            for engine in arms:
                items = [pair[engine] for pair in pairs.values()]
                scores = [
                    rating["score"]
                    for valid, rating in items
                    if valid and rating["score"] is not None
                ]
                severity = [
                    rating["severe"] for valid, rating in items if valid and rating["severe"]
                ]
                totals[engine] = {
                    "mean_score": round(mean(scores), 4) if scores else None,
                    "scores": len(scores),
                    "valid_replies": sum(valid for valid, _ in items),
                    "failed_replies": sum(not valid for valid, _ in items),
                    "severe_evaluated": len(severity),
                    "severe_count": severity.count("是"),
                    "severe_rate": severity.count("是") / len(severity) if severity else None,
                }
            for pair in pairs.values():
                (_, a), (_, b) = (pair[engine] for engine in arms)
                if a["score"] is not None and b["score"] is not None:
                    difference.append(b["score"] - a["score"])
            wins = sum(delta > 0 for delta in difference)
            losses = sum(delta < 0 for delta in difference)
            decisive = wins + losses
            result[cohort][role] = totals | {
                "pairs": len(difference),
                "wins": wins,
                "losses": losses,
                "ties": len(difference) - decisive,
                "paired_mean_delta": round(mean(difference), 4) if difference else None,
                "win_rate": wins / decisive if decisive else None,
                "win_interval_95pct": wilson95(wins, decisive),
            }
    return {"schema": SCHEMA, "results": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("--runs", type=Path, required=True)
    prep.add_argument("--output", type=Path, required=True)
    prep.add_argument("--key", type=Path, required=True)
    score = commands.add_parser("score")
    score.add_argument("--workbook", type=Path, required=True)
    score.add_argument("--key", type=Path, required=True)
    score.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.runs, args.output, args.key)
    else:
        key = json.loads(args.key.read_bytes())
        dump(args.output, summarize(key, read_ratings(args.workbook, key)))


if __name__ == "__main__":
    main()
