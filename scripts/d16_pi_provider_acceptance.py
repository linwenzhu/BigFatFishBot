#!/usr/bin/env python3
"""D16 acceptance runner: offline Core HTTP by default, paid path on approval.

Without ``--approve-paid`` the default is the S237 offline acceptance: isolated
CoreService / CoreDirectory + FastAPI + httpx.ASGITransport + the real Pi Worker
with a synthetic Fake Provider.  It performs no paid calls, reads no API key and
never touches the paid ledger.  ``--dry-run`` prints the configuration only.

A paid run requires all of:

  --approve-paid
  --max-paid-micros <positive>
  --max-requests <positive>
  --env-file <candidate env file>

The paid path keeps the existing D15 Provider/ModelBudget/Bot/AgentRuntime/Pi
Worker/Executor assembly.  It never switches provider automatically and never
prints API keys or message contents.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

SCENARIOS = ("A", "B", "C", "D", "E", "F")
FIXED_LEDGER = (
    Path.home()
    / "Library/Application Support/BigFatFishBot-D16/state/d16-acceptance-ledger.sqlite3"
)
FIXED_APPROVAL = "kimi-r2"
DEFAULT_WORKER_SCRIPT = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
PAID_SCENARIOS = frozenset({"A", "B", "C", "D", "F", "DF"})  # E is offline-only
HTTP_SCENARIOS = (
    "A",
    "B",
    "C",
    "DUAL",
    "REQUEST",
    "TOKEN",
    "COST",
    "ERROR",
    "DUPLICATE",
    "D",
    "F",
    "DF",
)
ALL_SCENARIOS = SCENARIOS + tuple(key for key in HTTP_SCENARIOS if key not in SCENARIOS)


def _profile_summary(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("profile_id", "provider_id", "adapter_type", "model", "active"):
        value = raw.get(key)
        if isinstance(value, (str, int, float)):
            out[key] = value
    return out


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, help="candidate env file; required for a paid run")
    parser.add_argument("--scenario", choices=ALL_SCENARIOS, action="append", default=None)
    parser.add_argument(
        "--core-http",
        action="store_true",
        help="run the S237 offline Core HTTP acceptance (default without --approve-paid)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print configuration only; do not run scenarios"
    )
    parser.add_argument(
        "--acceptance-root", type=Path, help="parent directory for isolated acceptance state"
    )
    parser.add_argument("--acceptance-timeout", type=float, default=60.0)
    parser.add_argument("--json", action="store_true", help="print the sanitized JSON report")
    parser.add_argument("--profile", help="optional expected active profile id")
    parser.add_argument("--expect-provider", help="optional provider id assertion")
    parser.add_argument("--worker-script", type=Path, default=DEFAULT_WORKER_SCRIPT)
    parser.add_argument("--node", default="/opt/homebrew/bin/node")
    parser.add_argument("--approve-paid", action="store_true")
    parser.add_argument("--max-paid-micros", type=int, default=0)
    parser.add_argument("--max-requests", type=int, default=0)
    parser.add_argument("--result-file", type=Path)
    parser.add_argument("--ledger-file", type=Path, help="ignored; global ledger path is fixed")
    parser.add_argument("--approval-id")
    parser.add_argument("--no-seed-history", action="store_true", help="rejected for paid mode")
    return parser.parse_args(argv)


def _core_http_imports():
    try:
        from .d16_core_acceptance import emit_report, run_http_acceptance
    except ImportError:
        from d16_core_acceptance import emit_report, run_http_acceptance
    return run_http_acceptance, emit_report


def _run_core_http(args: argparse.Namespace) -> int:
    """Run the S237 isolated HTTP acceptance; never spends provider money."""

    if args.approve_paid:
        print(
            "core_http=refused: --core-http is offline only and cannot be combined with "
            "--approve-paid",
            file=sys.stderr,
        )
        return 2
    selected = tuple(args.scenario) if args.scenario else None
    if selected and any(name not in HTTP_SCENARIOS for name in selected):
        print(
            "core_http=refused: only A/B/C/DUAL/REQUEST/TOKEN/COST/ERROR/DUPLICATE "
            "are available offline",
            file=sys.stderr,
        )
        return 2
    run_http_acceptance, emit_report = _core_http_imports()
    node = args.node if shutil.which(args.node) else shutil.which("node") or args.node
    report = asyncio.run(
        run_http_acceptance(
            root=args.acceptance_root,
            scenarios=selected,
            worker_script=args.worker_script.expanduser().absolute(),
            node=node,
            timeout=args.acceptance_timeout,
        )
    )
    return emit_report(report, result_file=args.result_file, as_json=args.json)


def _dry_run(args: argparse.Namespace) -> int:
    script = args.worker_script.expanduser().absolute()
    print("mode=dry-run")
    print("scenarios=", ",".join(args.scenario or SCENARIOS))
    print("profile=", args.profile or "<active profile>")
    print("expect_provider=", args.expect_provider or "<not asserted>")
    print("worker_script=", script, "exists=", script.is_file())
    print("node=", args.node)
    print("max_paid_micros=", max(0, args.max_paid_micros))
    print("max_requests=", max(0, args.max_requests))
    print("ledger_file=", FIXED_LEDGER)
    print("paid_execution=disabled (requires --approve-paid, positive limits and --env-file)")
    return 0


async def _run_paid(args: argparse.Namespace) -> int:
    if not args.approve_paid:
        print("paid_execution=disabled; --approve-paid is required", file=sys.stderr)
        return 2
    if args.max_paid_micros <= 0 or args.max_requests <= 0:
        print(
            "paid_execution=refused: positive --max-paid-micros and --max-requests are required",
            file=sys.stderr,
        )
        return 2
    if args.env_file is None or not args.env_file.is_file():
        print("paid_execution=refused: --env-file must exist", file=sys.stderr)
        return 2
    script = args.worker_script.expanduser().absolute()
    if not script.is_file():
        print("paid_execution=refused: Pi worker script not found", file=sys.stderr)
        return 2
    if not Path(args.node).is_file():
        print("paid_execution=refused: node executable not found", file=sys.stderr)
        return 2

    # Import only after the approval and input checks: dry-run never touches the
    # provider/key model layer.
    import httpx

    try:
        from .d16_acceptance_ledger import AcceptanceLedger, LedgerModel
    except ImportError:
        from d16_acceptance_ledger import (
            DEEPSEEK_APPROVAL,
            SEARCH_APPROVAL,
            AcceptanceLedger,
            LedgerModel,
            LedgerSearchProvider,
        )

    from bigfatfish.settings import Settings
    from bigfatfish.unified.model_control import ModelControl

    if args.max_paid_micros > 1_000_000 or args.max_requests > 20:
        print("paid_execution=refused: outside the 1 USD / 20 request approval", file=sys.stderr)
        return 2
    settings = Settings(_env_file=args.env_file)
    isolated = Path(tempfile.mkdtemp(prefix="d16-paid-acceptance-"))
    if args.ledger_file is not None or args.no_seed_history:
        print(
            "paid_execution=refused: ledger path/history is fixed and cannot be overridden",
            file=sys.stderr,
        )
        return 2
    expected_approval = DEEPSEEK_APPROVAL if args.profile == "deepseek" else FIXED_APPROVAL
    if args.approval_id and args.approval_id != expected_approval:
        print("paid_execution=refused: approval id is not pre-registered", file=sys.stderr)
        return 2
    args.approval_id = expected_approval
    ledger = AcceptanceLedger(FIXED_LEDGER, seed_history=True)
    summary = ledger.summary(expected_approval)
    search_summary = ledger.summary(SEARCH_APPROVAL)
    if (
        args.max_paid_micros > summary.approval_remaining_micros
        or args.max_requests > summary.approval_remaining_requests
    ):
        print(
            "paid_execution=refused: requested limits exceed the registered authorization",
            file=sys.stderr,
        )
        ledger.close()
        return 2
    print("ledger_spent_micros=", summary.global_spent_micros)
    print("ledger_requests=", summary.global_requests)
    print("ledger_remaining_micros=", summary.global_remaining_micros)
    print("ledger_remaining_requests=", summary.global_remaining_requests)
    if not args.scenario:
        ledger.close()
        print(
            "paid_execution=refused: paid runs require explicit --scenario; no default matrix",
            file=sys.stderr,
        )
        return 2
    expected_scenarios = tuple(args.scenario)
    if any(name not in PAID_SCENARIOS for name in expected_scenarios):
        ledger.close()
        print(
            "paid_execution=refused: only A/B/C/D/F/DF may run paid; E and offline controls are excluded",
            file=sys.stderr,
        )
        return 2
    if summary.approval_remaining_requests < len(expected_scenarios):
        ledger.close()
        print(
            "paid_execution=refused: requested scenarios exceed remaining request budget",
            file=sys.stderr,
        )
        return 2
    if args.profile and settings.model_provider != args.profile:
        # A profile assertion is checked after ModelControl resolves the active
        # profile; do not force a selector here.
        pass
    settings = settings.model_copy(
        update={
            "pi_runtime_enabled": True,
            "agent_runtime": "pi",
            "agent_tools_enabled": True,
            "pi_worker_command": args.node,
            "pi_worker_script": script,
            "agent_turn_total_requests": 8,
            "agent_turn_final_reserved_requests": 1,
            "conversation_turn_cost_micros": args.max_paid_micros,
            "conversation_turn_tokens": 1_000_000,
            "agent_model_loops": 3,
            # Acceptance-only: production default is 4. A search task may need
            # more read_url calls; this is reported, not treated as default.
            "agent_tool_calls": 6,
            "global_daily_requests": args.max_requests,
            "user_daily_requests": args.max_requests,
            "global_daily_cost_micros": args.max_paid_micros,
            "data_dir": isolated,
            "persona_dir": None,
            "plot_dir": None,
            "reply_delivery_file": isolated / "reply-delivery.json",
            "sillytavern_url": settings.sillytavern_url,
            "sillytavern_chromium": settings.sillytavern_chromium,
            "conversation_engine_by_persona": {"default": "sillytavern"},
            "agent_web_enabled": True,
        }
    )
    async with httpx.AsyncClient(trust_env=False, timeout=120) as http:
        control = ModelControl(settings, http)
        selected_profile = args.profile or control.active
        if selected_profile not in control.profiles:
            print(
                f"paid_execution=refused: profile {selected_profile} has no usable provider",
                file=sys.stderr,
            )
            return 2
        # Selecting an existing profile for this isolated acceptance run does
        # not modify the production model selection file.
        model = control.profiles[selected_profile]
        provider = getattr(getattr(model, "identity", None), "provider_id", None)
        ledger_model = LedgerModel(
            model, ledger, args.approval_id, "bootstrap", profile=selected_profile
        )
        search_hook = None
        if any(name in {"D", "DF"} for name in (args.scenario or [])):
            if search_summary.approval_remaining_requests < 1:
                print("paid_execution=refused: search sub-authorization exhausted", file=sys.stderr)
                ledger.close()
                return 2
            search_hook = lambda inner, operation: LedgerSearchProvider(  # noqa: E731
                inner, ledger, SEARCH_APPROVAL, "D", operation=operation
            )
        print("active_profile=", control.active)
        print("acceptance_profile=", selected_profile)
        if args.expect_provider and provider != args.expect_provider:
            print(
                f"paid_execution=refused: provider is {provider}, expected {args.expect_provider}",
                file=sys.stderr,
            )
            return 2
        rates = getattr(model, "rates", None)
        capabilities = getattr(model, "capabilities", None)
        print("mode=paid")
        print("provider=", provider)
        print("model=", getattr(model, "name", "<unknown>"))
        print("rates_configured=", bool(rates and rates.input > 0 and rates.output > 0))
        print("function_calling=", bool(capabilities and capabilities.function_calling))
        print("worker_script=", script)
        print("max_paid_micros=", args.max_paid_micros)
        print("max_requests=", args.max_requests)

        # The paid path uses the same isolated Core HTTP boundary as S246.
        # Fake-provider scenarios D/E/F are intentionally not reused for paid
        # calls; those need their own approved search/ST plan.
        from d16_core_acceptance import run_http_acceptance

        http_scenarios = tuple(
            name for name in expected_scenarios if name in {"A", "B", "C", "D", "F", "DF"}
        )
        report = await run_http_acceptance(
            root=isolated,
            scenarios=http_scenarios,
            worker_script=script,
            node=args.node,
            model=ledger_model,
            base_settings=settings,
            search_hook=search_hook,
            required=http_scenarios,
        )
        print("http_acceptance=", "PASS" if report.ok else "FAIL")
        print("http_acceptance_json=", json.dumps(report.as_dict(), ensure_ascii=False))
        ledger.close()
        return 0 if report.ok else 1


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.core_http and args.dry_run:
        print("--core-http and --dry-run are mutually exclusive", file=sys.stderr)
        return 2
    if args.approve_paid and args.dry_run:
        print("--dry-run and --approve-paid are mutually exclusive", file=sys.stderr)
        return 2
    if args.core_http or (not args.approve_paid and not args.dry_run):
        return _run_core_http(args)
    if not args.approve_paid:
        return _dry_run(args)
    return asyncio.run(_run_paid(args))


if __name__ == "__main__":
    raise SystemExit(main())
