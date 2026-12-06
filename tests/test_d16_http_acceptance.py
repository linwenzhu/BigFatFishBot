"""S237: the isolated Core HTTP acceptance path actually runs.

These tests exercise the real CoreService / CoreDirectory / FastAPI /
httpx.ASGITransport / receipt flow with the real Pi Worker and a synthetic
Fake Provider.  No channel adapter, network socket or paid supplier is used.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scripts.d16_core_acceptance import (
    BLOCKED,
    FAIL,
    PASS,
    AcceptanceReport,
    Check,
    CoreHttpAcceptance,
    ScenarioResult,
    run_http_acceptance,
)

WORKER = Path(__file__).resolve().parents[1] / "runtimes/pi/src/main.ts"
pytestmark = pytest.mark.skipif(
    not WORKER.is_file() or not shutil.which("node"),
    reason="Pi Worker or Node is not installed",
)


async def test_http_core_acceptance_a_b_c_and_channel_delivery(tmp_path):
    report = await run_http_acceptance(
        root=tmp_path,
        scenarios=("A", "B", "C", "DUAL"),
    )
    assert report.ok, report.as_dict()
    by_key = {result.scenario: result for result in report.results}
    assert set(by_key) == {"A", "B", "C", "DUAL"}
    for result in report.results:
        evidence = result.evidence
        assert result.status == PASS, result.as_dict()
        assert evidence["http_status"] == 202
        assert evidence["task_state"] == "completed"
        assert evidence["outbound_parts"] == 1
        assert evidence["outbound_outcome"] == "accepted"
        assert evidence["turns"] == 1
        assert evidence["receipt_accepted"] is True
        assert evidence["receipt_idempotent"] is True
        assert evidence["claim_once"] is True
        assert evidence["duplicate_status"] == 202
        assert evidence["duplicate_stable"] is True
        assert evidence["reply_chars"] > 0
        assert evidence["reply_error_sentinel"] is False

    ordinary = by_key["A"].evidence
    assert ordinary["configured_runtime"] == "pi"
    assert ordinary["executed_runtime"] == "legacy"
    assert ordinary["new_run_ids"] == []
    assert ordinary["provider_calls"] == 1
    assert ordinary["planning_calls"] == 0
    assert ordinary["final_prompt_has_evidence"] is False

    single = by_key["B"].evidence
    assert single["new_run_ids"]
    assert single["configured_runtime"] == "pi"
    assert single["executed_runtime"] == "pi"
    assert single["fallback"] is False
    assert single["provider_calls"] == 3
    assert single["planning_calls"] == 2
    assert single["metered_requests"] == 3
    assert single["tool_names"] == ["calculator"]
    assert single["tool_rows"] == {"calculator": 1}
    assert single["calculator_arguments_seen"] is True
    assert single["calculator_result_seen"] is True
    assert single["final_prompt_has_evidence"] is True
    assert single["final_prompt_has_calculator"] is True

    sequential = by_key["C"].evidence
    assert sequential["new_run_ids"]
    assert sequential["new_run_ids"] != single["new_run_ids"]
    assert sequential["executed_runtime"] == "pi"
    assert sequential["fallback"] is False
    assert sequential["provider_calls"] == 4
    assert sequential["planning_calls"] == 3
    assert sequential["metered_requests"] == 4
    assert sequential["tool_names"] == ["calculator", "datetime"]
    assert sequential["tool_rows"] == {"calculator": 1, "datetime": 1}
    assert sequential["second_planning_saw_first"] is True
    assert sequential["datetime_real"] is True
    assert sequential["final_prompt_has_evidence"] is True
    assert sequential["final_prompt_has_calculator"] is True
    assert sequential["final_prompt_has_datetime"] is True

    second_channel = by_key["DUAL"].evidence
    assert second_channel["channel"] == "ilink"
    assert second_channel["cross_store_isolated"] is True
    assert second_channel["new_run_ids"] == []
    assert second_channel["provider_calls"] == 1


async def test_http_core_acceptance_budget_cost_and_negative_controls(tmp_path):
    report = await run_http_acceptance(
        root=tmp_path,
        scenarios=("REQUEST", "TOKEN", "COST", "ERROR", "DUPLICATE"),
    )
    assert report.ok, report.as_dict()
    by_key = {result.scenario: result for result in report.results}

    request = by_key["REQUEST"]
    assert request.status == PASS
    assert request.expectation == "success"
    assert request.evidence["provider_calls"] == 2
    assert request.evidence["planning_calls"] == 1
    assert request.evidence["final_calls"] == 1
    assert request.evidence["tool_names"] == ["calculator"]
    assert request.evidence["final_prompt_has_calculator"] is True
    assert request.evidence["receipt_accepted"] is True
    assert request.evidence["turns"] == 1

    for key in ("TOKEN", "COST"):
        evidence = by_key[key].evidence
        assert by_key[key].status == PASS
        assert evidence["provider_calls"] == 1
        assert evidence["planning_calls"] == 0
        assert evidence["final_calls"] == 1
        assert evidence["reply_error_sentinel"] is False
        assert evidence["receipt_accepted"] is True
        assert evidence["outbound_parts"] == 1
        assert evidence["turns"] == 1

    error = by_key["ERROR"]
    assert error.status == PASS
    assert error.expectation == "must_not_pass"
    assert error.evidence["would_pass"] is False
    assert error.evidence["reply_error_sentinel"] is True
    assert error.evidence["provider_calls"] == 3
    assert error.evidence["outbound_parts"] == 1
    # The delivered text is a non-empty provider-error notice, not an answer.
    assert error.evidence["turns"] == 0

    duplicate = by_key["DUPLICATE"]
    assert duplicate.status == PASS
    assert duplicate.expectation == "must_not_pass"
    assert duplicate.evidence["would_pass"] is False
    assert duplicate.evidence["tool_calls"] >= 2
    assert duplicate.evidence["receipt_accepted"] is True


def test_required_failure_and_blocked_are_nonzero():
    failed = ScenarioResult(
        "X",
        "synthetic failure",
        FAIL,
        "success",
        True,
        "qq",
        (Check("synthetic", False),),
    )
    report = AcceptanceReport((failed,))
    assert report.ok is False
    assert report.exit_code == 1

    blocked = ScenarioResult(
        "Y",
        "synthetic block",
        BLOCKED,
        "success",
        True,
        "qq",
        (Check("harness_ready", False),),
        {},
        "missing harness",
    )
    assert AcceptanceReport((blocked,)).exit_code == 2


def test_unknown_http_scenario_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="unknown acceptance scenario"):
        CoreHttpAcceptance(root=tmp_path, scenarios=("NOT-A-SCENARIO",))


def test_acceptance_script_defaults_to_offline_http():
    from scripts.d16_pi_provider_acceptance import main

    node = shutil.which("node")
    assert node is not None
    assert main(["--node", node, "--worker-script", str(WORKER)]) == 0


def test_acceptance_script_core_http_refuses_paid_mode():
    from scripts.d16_pi_provider_acceptance import main

    assert main(["--core-http", "--approve-paid"]) == 2
    assert main(["--core-http", "--dry-run"]) == 2
    assert main(["--dry-run"]) == 0


async def test_skipping_a_required_scenario_cannot_pass(tmp_path):
    report = await run_http_acceptance(root=tmp_path, scenarios=("A",), required=("A", "D"))
    assert report.ok is False
    assert report.exit_code == 1
    assert report.missing_required == ("D",)
    assert any(item.scenario == "D" and item.status == FAIL for item in report.failures)


def test_paid_cli_refuses_offline_scenario_and_dry_run_combination(tmp_path):
    from scripts.d16_pi_provider_acceptance import main

    env = tmp_path / "core.env"
    env.write_text("AGENT_RUNTIME=legacy\n")
    assert main(["--approve-paid", "--dry-run"]) == 2
    assert main(["--approve-paid", "--env-file", str(env), "--scenario", "E"]) == 2
