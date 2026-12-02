"""Score quick preferences separately from optional detailed ratings."""

import argparse
import json
from collections import Counter
from math import sqrt
from pathlib import Path
from statistics import mean

from .ratings import Rating, dump


def wilson95(wins: int, total: int) -> list[float] | None:
    if not total:
        return None
    z = 1.95996398454
    rate = wins / total
    denominator = 1 + z**2 / total
    center = (rate + z**2 / (2 * total)) / denominator
    margin = z * sqrt((rate * (1 - rate) + z**2 / (4 * total)) / total) / denominator
    return [round(max(0, center - margin), 4), round(min(1, center + margin), 4)]


def summarize(key: dict, exports: list[dict]) -> dict:
    mapping = key["mapping"]
    case_codes = {}
    for code, details in mapping.items():
        case = code.split("-reply-")[0]
        case_codes.setdefault(case, {})[details["engine"]] = code

    candidates = sorted(set(row["engine"] for row in mapping.values()) - {"legacy"})
    books = []
    for entry in exports:
        if entry["sheet_id"] != key["sheet_id"] or entry["cases"].keys() != case_codes.keys():
            raise ValueError("Review does not match the issued sheet")
        if entry["ratings"].keys() - mapping.keys():
            raise ValueError("Unknown detailed reply rating")
        ratings = {code: Rating.model_validate(row) for code, row in entry["ratings"].items()}
        for rating in ratings.values():
            rating.weighted()
        for case, choices in case_codes.items():
            preference = entry["cases"][case]
            eligible = {value for value in choices.values() if mapping[value]["available"]}
            allowed_best = (eligible | {"tie"}) if eligible else {"", "tie"}
            if (
                preference["best"] not in allowed_best
                or preference["worst"] not in eligible | {""}
                or (preference["worst"] and preference["best"] == preference["worst"])
                or set(preference.get("severe", [])) - eligible
            ):
                raise ValueError("Invalid anonymous preference")
        books.append((entry["cases"], ratings))

    results = {}
    for role in ("all", "vera", "taffy"):
        results[role] = {}
        for engine in candidates:
            preferences = Counter()
            ratings_delta = []
            flags = Counter()
            delivery = Counter()
            for case, choices in case_codes.items():
                left, right = choices["legacy"], choices[engine]
                if role not in {"all", mapping[left]["role"]}:
                    continue
                for side, code in (("legacy", left), ("candidate", right)):
                    delivery[f"{side}_total"] += 1
                    delivery[f"{side}_failed"] += not mapping[code]["available"]
                if not mapping[left]["available"] or not mapping[right]["available"]:
                    continue
                for decisions, scores in books:
                    choice = decisions[case]
                    best, worst = choice["best"], choice["worst"]
                    if best == "tie":
                        preferences["ties"] += 1
                    elif best == right or worst == left:
                        preferences["wins"] += 1
                    elif best == left or worst == right:
                        preferences["losses"] += 1
                    else:
                        preferences["unknown"] += 1
                    for side, code in (("legacy", left), ("candidate", right)):
                        rating = scores.get(code)
                        severe = set(choice.get("severe", []))
                        flags[f"{side}_marked"] += code in severe or bool(
                            rating and "severe" in rating.flags
                        )
                        flags[f"{side}_detailed"] += rating is not None
                        flags[f"{side}_detailed_severe"] += bool(
                            rating and (code in severe or "severe" in rating.flags)
                        )
                    if left in scores and right in scores:
                        ratings_delta.append(scores[right].weighted() - scores[left].weighted())
            decisive = preferences["wins"] + preferences["losses"]
            results[role][engine] = {
                "delivery": dict(delivery),
                "preference": {
                    name: preferences[name] for name in ("wins", "losses", "ties", "unknown")
                },
                "win_rate_excluding_ties": preferences["wins"] / decisive if decisive else None,
                "decisive_win_wilson_95pct": wilson95(preferences["wins"], decisive)
                if len(books) == 1
                else None,
                "detailed_paired_scores": len(ratings_delta),
                "weighted_score_delta": round(mean(ratings_delta), 4) if ratings_delta else None,
                "severe_marks": dict(flags),
                "detailed_severe_rates": {
                    side: flags[f"{side}_detailed_severe"] / flags[f"{side}_detailed"]
                    if flags[f"{side}_detailed"]
                    else None
                    for side in ("legacy", "candidate")
                },
            }
    split_preferences = sum(
        len({book[0][case]["best"] for book in books}) > 1 for case in case_codes
    )
    return {
        "reviewers": len(books),
        "preference_disagreement_cases": split_preferences,
        "by_role": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--review", required=True, action="append", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    dump(
        args.output,
        summarize(
            json.loads(args.key.read_bytes()),
            [json.loads(path.read_bytes()) for path in args.review],
        ),
    )


if __name__ == "__main__":
    main()
