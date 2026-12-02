"""Prepare a paired, shuffled review sheet and score completed human ratings."""

import argparse
import json
import random
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .cases import load_cases

WEIGHTS = {
    "social": 25,
    "relationship": 20,
    "persona": 20,
    "repair": 15,
    "naturalness": 15,
    "practicality": 5,
}
FLAGS = {"severe", "mechanical", "repetitive", "drift", "fabricated", "fact_error", "isolation"}


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    engine: str
    reply: str = Field(min_length=1)
    status: str


class Rating(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scores: dict[str, int]
    flags: set[str] = Field(default_factory=set)

    def weighted(self) -> float:
        if self.scores.keys() != WEIGHTS.keys() or not self.flags <= FLAGS:
            raise ValueError("Invalid dimensions or flags")
        if any(not 0 <= value <= 4 for value in self.scores.values()):
            raise ValueError("Score must be in 0–4")
        return sum(self.scores[key] * weight for key, weight in WEIGHTS.items()) / 100


def make_blind(rows: list[Reply], *, seed: int, dataset: str):
    cases = {case.id: case for case in load_cases(dataset)}
    engines = {reply.engine for reply in rows}
    if len(engines) < 2:
        raise ValueError("At least two engines are required")
    replies = {(row.case_id, row.engine): row.reply for row in rows if row.status == "real_model"}
    if len(replies) != len(rows) or replies.keys() != {(c, e) for c in cases for e in engines}:
        raise ValueError("Blind sheet requires exactly one real model reply per case and engine")
    rng = random.Random(seed)
    blind = []
    key = {}
    for case in cases.values():
        order = sorted(engines)
        rng.shuffle(order)
        choices = []
        for index, engine in enumerate(order, 1):
            code = f"{case.id}-reply-{index}"
            key[code] = engine
            choices.append({"code": code, "reply": replies[case.id, engine]})
        blind.append(case.model_dump() | {"responses": choices})
    return blind, key


def compare(key: dict[str, str], ratings: dict[str, Rating], *, baseline: str):
    if key.keys() != ratings.keys() or baseline not in key.values():
        raise ValueError("Rating sheet is incomplete or baseline is missing")
    cases = {}
    for code, engine in key.items():
        case, _ = code.rsplit("-reply-", 1)
        cases.setdefault(case, {})[engine] = ratings[code]
    summary = {}
    for engine in sorted(set(key.values()) - {baseline}):
        outcomes = Counter()
        flags = Counter()
        increase = 0.0
        for case in cases.values():
            rating, control = case[engine], case[baseline]
            difference = rating.weighted() - control.weighted()
            outcomes["wins" if difference > 0 else "ties" if difference == 0 else "losses"] += 1
            increase += difference
            flags.update("candidate_" + flag for flag in rating.flags)
            flags.update("baseline_" + flag for flag in control.flags)
        summary[engine] = {
            "pair_count": len(cases),
            "wins": outcomes["wins"],
            "ties": outcomes["ties"],
            "losses": outcomes["losses"],
            "weighted_difference": round(increase / len(cases), 4),
            "flags": dict(flags),
        }
    return summary


def dump(path: Path, data) -> None:
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, ensure_ascii=False, indent=2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    blind = commands.add_parser("blind")
    blind.add_argument("--input", required=True, type=Path)
    blind.add_argument("--output", required=True, type=Path)
    blind.add_argument("--key", required=True, type=Path)
    blind.add_argument("--seed", required=True, type=int)
    blind.add_argument(
        "--set", required=True, choices=("screening", "formal", "holdout", "persona")
    )
    score = commands.add_parser("score")
    score.add_argument("--key", required=True, type=Path)
    score.add_argument("--ratings", required=True, type=Path)
    score.add_argument("--baseline", required=True)
    score.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.command == "blind":
        raw = json.loads(args.input.read_text(encoding="utf-8"))
        rows, key = make_blind(
            [Reply.model_validate(item) for item in raw], seed=args.seed, dataset=args.set
        )
        dump(args.output, rows)
        dump(args.key, key)
    else:
        key = json.loads(args.key.read_text(encoding="utf-8"))
        raw = json.loads(args.ratings.read_text(encoding="utf-8"))
        ratings = {code: Rating.model_validate(row) for code, row in raw.items()}
        dump(args.output, compare(key, ratings, baseline=args.baseline))


if __name__ == "__main__":
    main()
