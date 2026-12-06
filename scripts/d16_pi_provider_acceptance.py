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
FIXED_APPROVAL = "kimi-r1"
DEFAULT_WORKER_SCRIPT = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
PAID_SCENARIOS = frozenset(SCENARIOS)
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
    parser.add_argument("--approval-id", default="kimi-r1")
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
        from d16_acceptance_ledger import AcceptanceLedger, LedgerModel

    from bigfatfish.bot import Bot
    from bigfatfish.budget import BudgetExceeded
    from bigfatfish.model import (
        ModelCapabilityError,
        ModelRateLimited,
        ModelTimeout,
        ModelUnavailable,
    )
    from bigfatfish.settings import Settings
    from bigfatfish.store import Store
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
    if args.approval_id != FIXED_APPROVAL:
        print("paid_execution=refused: approval id is not pre-registered", file=sys.stderr)
        return 2
    ledger = AcceptanceLedger(FIXED_LEDGER, seed_history=True)
    ledger.register(
        FIXED_APPROVAL,
        provider="kimi",
        profile="kimi",
        model="kimi-k3.1-pro",
        max_micros=args.max_paid_micros,
        max_requests=args.max_requests,
    )
    summary = ledger.summary(FIXED_APPROVAL)
    print("ledger_spent_micros=", summary.spent_micros)
    print("ledger_requests=", summary.requests)
    print("ledger_remaining_micros=", summary.remaining_micros)
    print("ledger_remaining_requests=", summary.remaining_requests)
    expected_scenarios = args.scenario or list(SCENARIOS)
    if any(name not in PAID_SCENARIOS for name in expected_scenarios):
        ledger.close()
        print(
            "paid_execution=refused: DUAL/REQUEST/TOKEN/COST/ERROR/DUPLICATE are offline only",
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
            "agent_turn_total_requests": 4,
            "agent_turn_final_reserved_requests": 1,
            "conversation_turn_cost_micros": args.max_paid_micros,
            "conversation_turn_tokens": 80_000,
            "agent_model_loops": 3,
            "agent_tool_calls": 4,
            "global_daily_requests": args.max_requests,
            "user_daily_requests": args.max_requests,
            "global_daily_cost_micros": args.max_paid_micros,
            "data_dir": isolated,
            "persona_dir": None,
            "plot_dir": None,
            "reply_delivery_file": isolated / "reply-delivery.json",
            "sillytavern_url": "",
            "sillytavern_chromium": None,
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
        ledger.register(
            FIXED_APPROVAL,
            provider=str(provider),
            profile=selected_profile,
            model=str(getattr(model, "name", "unknown")),
            max_micros=args.max_paid_micros,
            max_requests=args.max_requests,
        )
        ledger_model = LedgerModel(
            model, ledger, FIXED_APPROVAL, "bootstrap", profile=selected_profile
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

        async with Store.open(":memory:") as store:
            user = "d16-acceptance-synthetic"
            await store.register(user)
            await store.set_state(user, "allowed")
            await store.consent(user)
            scope = getattr(model, "consent_scope", None)
            if scope:
                await store.grant_model_consent(user, scope)
            bot = Bot(settings, store, ledger_model)
            records: list[dict[str, Any]] = []

            async def usage() -> tuple[int, int, int]:
                requests, input_tokens, output_tokens = await store.usage(None)
                return requests, input_tokens, output_tokens

            try:
                for name in expected_scenarios:
                    ledger_model._scenario = name
                    before = await usage()
                    before_cost = await store.model_cost_today()
                    if before[0] >= args.max_requests or before_cost >= args.max_paid_micros:
                        records.append({"scenario": name, "status": "stopped_budget"})
                        break
                    record: dict[str, Any] = {
                        "scenario": name,
                        "runtime_configured": bot.agent.runtime_mode,
                        "provider": provider,
                        "model": getattr(model, "name", None),
                    }
                    try:
                        if name == "A":
                            reply = await bot.chat(user, "你好，请用一句话回应。")
                            if bot.agent.pi_runtime is not None:
                                record["pi_running"] = bot.agent.pi_runtime.status()["running"]
                        elif name == "B":
                            reply = await bot.chat(user, "比较两个方案的成本差额 125*0.85")
                        elif name == "C":
                            reply = await bot.chat(
                                user, "比较两个方案的成本差额 125*0.85，并核对当前时间"
                            )
                        elif name == "D":
                            reply = await bot.chat(
                                user, "搜索公开的 DeepSeek 官方文档并核对", explicit_search=True
                            )
                        elif name == "E":
                            reply = await bot.chat(
                                user, "比较两个方案的成本差额 125*0.85，并继续请求工具"
                            )
                        else:
                            reply = await bot.chat(user, "比较两个方案的成本差额 125*0.85")
                        after = await usage()
                        after_cost = await store.model_cost_today()
                        last = (
                            bot.agent.pi_runtime.last_runs[-1]
                            if bot.agent.pi_runtime and bot.agent.pi_runtime.last_runs
                            else None
                        )
                        record.update(
                            {
                                "status": "ok",
                                "reply_success": bool(reply),
                                "requests_delta": after[0] - before[0],
                                "input_tokens_delta": after[1] - before[1],
                                "output_tokens_delta": after[2] - before[2],
                                "cost_micros_delta": max(0, after_cost - before_cost),
                                "tool_calls": last.tool_calls if last else 0,
                                "model_calls": last.model_calls if last else 0,
                                "tool_success_count": last.tool_success_count if last else 0,
                                "tool_names": [
                                    event.get("toolName")
                                    for event in (last.events if last else ())
                                    if event.get("type") == "tool_execution_start"
                                ],
                                "executed_runtime": last.executed_runtime if last else None,
                                "fallback": last.fallback if last else False,
                            }
                        )
                    except (
                        BudgetExceeded,
                        ModelTimeout,
                        ModelRateLimited,
                        ModelUnavailable,
                        ModelCapabilityError,
                    ) as error:
                        after = await usage()
                        after_cost = await store.model_cost_today()
                        record.update(
                            {
                                "status": "error",
                                "error": type(error).__name__,
                                "requests_delta": after[0] - before[0],
                                "input_tokens_delta": after[1] - before[1],
                                "output_tokens_delta": after[2] - before[2],
                                "cost_micros_delta": max(0, after_cost - before_cost),
                            }
                        )
                    records.append(record)
                    if record.get("requests_delta", 0) and (
                        (await usage())[0] >= args.max_requests
                        or await store.model_cost_today() >= args.max_paid_micros
                    ):
                        break
                if args.result_file:
                    args.result_file.write_text(json.dumps(records, ensure_ascii=False, indent=2))
                print("records=", json.dumps(records, ensure_ascii=False))
                return 0
            finally:
                await bot.agent.close()
                ledger.close()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.core_http and args.dry_run:
        print("--core-http and --dry-run are mutually exclusive", file=sys.stderr)
        return 2
    if args.core_http or (not args.approve_paid and not args.dry_run):
        return _run_core_http(args)
    if not args.approve_paid:
        return _dry_run(args)
    return asyncio.run(_run_paid(args))


if __name__ == "__main__":
    raise SystemExit(main())
