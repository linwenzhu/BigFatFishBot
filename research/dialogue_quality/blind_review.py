"""Export a self-contained review page with no identity or runtime-cost data."""

import argparse
import json
import random
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from .cases import load_cases
from .round2_report import file_rows

EXCLUDED = "spark-hybrid"


def export(source: Path, output: Path, key_out: Path, *, candidate: str | None = None) -> None:
    if candidate:
        sheet, mapping = holdout_sheet(source, candidate)
    else:
        sheet = json.loads((source / "blind-sheet-v2.json").read_bytes())
        mapping = json.loads((source / "blind-key-v2.json").read_bytes())
    cases, labels = [], {}
    rng = random.SystemRandom()
    for scene in sheet:
        choices = [
            item for item in scene["responses"] if mapping[item["code"]]["engine"] != EXCLUDED
        ]
        if len(choices) != (2 if candidate else 3):
            raise ValueError("Unexpected candidate count")
        rng.shuffle(choices)
        responses = []
        for index, item in enumerate(choices, 1):
            code = f"{scene['id']}-reply-{index}"
            labels[code] = mapping[item["code"]] | {"original_code": item["code"]}
            responses.append({"code": code, "status": item["status"], "reply": item["reply"]})
        cases.append(
            {name: scene[name] for name in ("id", "role", "user", "history")}
            | {
                "responses": responses,
            }
        )
    identity = sha256(json.dumps(cases, ensure_ascii=False).encode()).hexdigest()[:24]
    payload = json.dumps({"id": identity, "cases": cases}, ensure_ascii=False).replace(
        "<", "\\u003c"
    )
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    with output.open("x", encoding="utf-8") as handle:
        handle.write(template.replace("__D11_FIXTURE__", payload))
    with key_out.open("x", encoding="utf-8") as handle:
        json.dump(
            {"sheet_id": identity, "review_id": uuid4().hex, "mapping": labels},
            handle,
            ensure_ascii=False,
            indent=2,
        )


def holdout_sheet(source: Path, candidate: str) -> tuple[list, dict]:
    cases = load_cases("holdout")
    scenes = {case.id: case.model_dump() | {"responses": []} for case in cases}
    mapping = {}
    for engine in ("legacy", candidate):
        suffix = ".jsonl" if engine == "maibot" else ".json"
        seen = set()
        for row in file_rows(source / (engine + suffix)):
            case_id, status = row["case_id"], row["status"]
            if (
                case_id not in scenes
                or case_id in seen
                or row["engine"] != engine
                or status not in {"real_model", "failed", "partial"}
            ):
                raise ValueError("Invalid holdout result provenance")
            seen.add(case_id)
            scene = scenes[case_id]
            code = f"{case_id}-reply-{len(scene['responses']) + 1}"
            available = status == "real_model" and bool(row.get("reply", "").strip())
            mapping[code] = {"engine": engine, "role": scene["role"], "available": available}
            scene["responses"].append(
                {
                    "code": code,
                    "status": "delivered" if available else "failed",
                    "reply": row["reply"] if available else None,
                }
            )
        if seen != scenes.keys():
            raise ValueError("Holdout is missing attempts including failures")
    return list(scenes.values()), mapping


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--holdout-candidate", choices=("maibot", "sillytavern"))
    args = parser.parse_args()
    export(args.source, args.output, args.key, candidate=args.holdout_candidate)


if __name__ == "__main__":
    main()
