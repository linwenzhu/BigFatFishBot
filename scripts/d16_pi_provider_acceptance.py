#!/usr/bin/env python3
"""Offline preparation for D16 real-provider acceptance.

The default mode never contacts a provider and never reads API keys.  A paid
run requires both an explicit --approve-paid flag and a separate reviewer
approval; this repository revision intentionally stops before that boundary.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

SCENARIOS = (
    "ordinary_chat_does_not_start_pi",
    "calculator_single_tool",
    "calculator_then_datetime_sequential",
    "web_search_and_evidence",
    "tool_error_and_budget_limit",
)


def profile_summary(path: Path) -> dict[str, str]:
    """Return only non-secret provider/profile identifiers."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    result: dict[str, str] = {}
    for key in ("profile_id", "provider_id", "adapter_type", "model", "active"):
        value = raw.get(key)
        if isinstance(value, (str, int, float)):
            result[key] = str(value)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profiles",
        type=Path,
        default=Path(os.environ.get("MODEL_PROFILES_FILE", "state/model-profiles.json")),
    )
    parser.add_argument(
        "--selection",
        type=Path,
        default=Path(os.environ.get("MODEL_SELECTION_FILE", "state/model-selection.json")),
    )
    parser.add_argument("--provider", default="aihubmix")
    parser.add_argument(
        "--approve-paid",
        action="store_true",
        help="explicitly acknowledge a separately approved paid run",
    )
    parser.add_argument("--max-paid-micros", type=int, default=0)
    args = parser.parse_args()

    print("mode=dry-run")
    print("provider=", args.provider)
    print("scenarios=", ",".join(SCENARIOS))
    print("profile_keys=", sorted(profile_summary(args.profiles)))
    print("selection_keys=", sorted(profile_summary(args.selection)))
    print("max_paid_micros=", max(0, args.max_paid_micros))
    print("runtime=legacy_by_default")
    print("worker_pid_required=false_in_dry_run")
    if not args.approve_paid:
        print("paid_execution=disabled (pass --approve-paid only after explicit approval)")
        return 0
    print(
        "paid_execution=blocked: this revision contains no approved paid runner; "
        "obtain reviewer approval before adding one",
        file=sys.stderr,
    )
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
