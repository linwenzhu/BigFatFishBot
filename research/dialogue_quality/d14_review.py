"""Freeze D14 review cohorts and reuse D11's anonymous 0–4 score contract."""

import argparse
import json
import secrets
from hashlib import sha256
from pathlib import Path

from .aggregate_review import HEADERS, SCHEMA, read_ratings, summarize
from .d14_expression import EXAMPLES, HOLDOUT, REGRESSION
from .ratings import dump

ARMS = ("baseline", "candidate")


def freeze(candidate_version: str) -> dict:
    if not candidate_version.strip():
        raise ValueError("需要已审核候选版本号")
    plan = {
        "candidate_version": candidate_version,
        "personas": {"vera": 6, "taffy": 2},
        "model": "deepseek-flash",
        "engine": "sillytavern",
        "thinking": "disabled",
        "temperature_override": None,
        "arms": ARMS,
        "fixed_context": True,
        "paid_calls_planned": 2 * len(HOLDOUT),
        "cohorts": {
            "development": [row.id for row in EXAMPLES if row.split == "development"],
            "human_rewrite": [row.id for row in EXAMPLES if row.split == "human_rewrite"],
            "fixed_regression": list(REGRESSION),
            "independent_holdout": ["d14-" + row[0] for row in HOLDOUT],
        },
        "holdout": [
            {"id": "d14-" + key, "role": role, "history": history, "user": user}
            for key, role, user, history, _ in HOLDOUT
        ],
    }
    return plan | {"plan_id": sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()[:24]}


def prepare(plan, results, output: Path, key: Path):
    expected = {(case["id"], arm) for case in plan["holdout"] for arm in ARMS}
    seen = {}
    for row in results:
        item = row["case_id"], row["arm"]
        if (
            item not in expected
            or item in seen
            or row.get("plan_id") != plan["plan_id"]
            or row.get("status") not in {"real_model", "failed", "partial"}
        ):
            raise ValueError("结果来源与冻结矩阵不符")
        seen[item] = row
    if seen.keys() != expected:
        raise ValueError("结果需保留所有失败和成功格")
    rng = secrets.SystemRandom()
    rows, mapping = [], {}
    for case in plan["holdout"]:
        order = list(ARMS)
        rng.shuffle(order)
        for index, arm in enumerate(order, 1):
            row = seen[case["id"], arm]
            code = f"{case['id']}-R{index}"
            reply = row.get("reply", "")
            valid = row["status"] == "real_model" and bool(reply.strip())
            rows.append(
                [
                    code,
                    case["role"],
                    "\n".join([*case["history"], case["user"]]),
                    reply if valid else "本轮生成失败",
                    None,
                    None,
                    None,
                ]
            )
            mapping[code] = {
                "case": case["id"],
                "engine": arm,
                "role": case["role"],
                "cohort": "independent_holdout",
                "valid": valid,
            }
    identity = secrets.token_hex(12)
    dump(output, {"id": identity, "headings": HEADERS, "rows": rows})
    dump(key, {"id": identity, "schema": SCHEMA, "mapping": mapping, "plan_id": plan["plan_id"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("version")
    plan.add_argument("output", type=Path)
    blind = commands.add_parser("blind")
    for field in ("plan", "results", "output", "key"):
        blind.add_argument(field, type=Path)
    score = commands.add_parser("score")
    for field in ("workbook", "key", "output"):
        score.add_argument(field, type=Path)
    args = parser.parse_args()
    if args.action == "plan":
        dump(args.output, freeze(args.version))
    elif args.action == "blind":
        prepare(
            json.loads(args.plan.read_bytes()),
            json.loads(args.results.read_bytes()),
            args.output,
            args.key,
        )
    else:
        key = json.loads(args.key.read_bytes())
        dump(args.output, summarize(key, read_ratings(args.workbook, key), arms=ARMS))


if __name__ == "__main__":
    main()
