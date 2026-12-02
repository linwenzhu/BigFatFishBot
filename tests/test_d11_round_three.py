import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from test_unified_core_v2 import QQ, SyntheticModel

from bigfatfish.budget import ModelBudget
from bigfatfish.conversation import EngineManager, GenerationRequest, GenerationResult
from bigfatfish.model import ModelUnavailable
from bigfatfish.settings import Settings
from bigfatfish.store import Store
from bigfatfish.unified.api import create_app
from bigfatfish.unified.service import CoreService
from research.dialogue_quality.blind_review import export, holdout_sheet
from research.dialogue_quality.cases import load_cases
from research.dialogue_quality.experiment import (
    Ledger,
    application,
    normalize,
    normalized_request,
    preflight_provider,
)
from research.dialogue_quality.review_analyze import summarize
from research.dialogue_quality.study_budget import Registry, plan


def test_fingerprint_preserves_all_fields_but_native_message_alias():
    def request(alias="m-old", timestamp="10:10", text="历史", temperature=0.48, func="reply"):
        return {
            "model": "deepseek-flash",
            "temperature": temperature,
            "tools": [{"function": {"name": func}}],
            "messages": [
                {"role": "system", "content": "仅合成甲角色"},
                {
                    "role": "user",
                    "content": f'<message msg_id="{alias}" time="{timestamp}">\n{text}',
                },
            ],
        }

    reference = normalized_request(request())[0]
    assert normalized_request(request(alias="m-new"))[0] == reference
    assert all(
        normalized_request(variant)[0] != reference
        for variant in (
            request(timestamp="10:11"),
            request(text="另一历史"),
            request(temperature=0.8),
            request(func="wait"),
            request() | {"messages": [{"role": "system", "content": "他人角色"}]},
        )
    )


def test_approval_cannot_reset_budget_or_add_scopes(tmp_path):
    root = tmp_path / "approval"
    registry = Registry(root)
    selected = plan("holdout", "sillytavern")
    approval = registry.authorize(selected, 350, "isolated fixture approval")
    with pytest.raises(ValueError, match="already registered"):
        registry.authorize(selected, 350, "duplicate fixture approval")
    wire, prompt = normalize(
        {
            "model": "deepseek-flash",
            "messages": [{"role": "user", "content": "合成"}],
            "max_tokens": 100,
        },
        "legacy",
    )
    ledger = Ledger(approval.ledger, max_micros=approval.max_micros, approval=approval)
    with pytest.raises(HTTPException) as other:
        ledger.reserve("maibot", selected.cases[0], wire, prompt)
    assert other.value.status_code == 404
    ledger.reserve("legacy", selected.cases[0], wire, prompt)
    reopened = Registry(root).open(selected.id)
    with pytest.raises(HTTPException) as exhausted:
        Ledger(reopened.ledger, max_micros=reopened.max_micros, approval=reopened).reserve(
            "legacy", selected.cases[1], wire, prompt
        )
    assert exhausted.value.status_code == 429
    approval.ledger.replace(tmp_path / "retained.sqlite")
    with pytest.raises(ValueError, match="cannot be reset|refusing to recreate"):
        Registry(root).open(selected.id)
    assert not approval.ledger.exists()


@pytest.mark.asyncio
async def test_registered_matrix_is_enforced_at_the_gateway(tmp_path):
    fixed = plan("long-fixed", "sillytavern")
    rolling = plan("long-screen", "sillytavern")
    assert set(fixed.cases).isdisjoint(rolling.cases)
    approval = Registry(tmp_path / "approval").authorize(fixed, 5_000, "fixture matrix")
    ledger = Ledger(approval.ledger, max_micros=approval.max_micros, approval=approval)
    async with httpx.AsyncClient(transport=httpx.MockTransport(preflight_provider)) as provider:
        api = application(ledger, provider, upstream_key="offline", lab_token="f" * 40)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api),
            base_url="http://d11.invalid",
            headers={"Authorization": "Bearer " + "f" * 40},
        ) as channel:
            payload = {
                "model": "deepseek-flash",
                "messages": [{"role": "user", "content": "合成"}],
                "max_tokens": 100,
            }
            for route in (f"/legacy/{rolling.cases[0]}", f"/maibot/{fixed.cases[0]}"):
                denied = await channel.post(route + "/v1/chat/completions", json=payload)
                assert denied.status_code == 404
            valid = await channel.post(
                f"/legacy/{fixed.cases[0]}/v1/chat/completions", json=payload
            )
            assert valid.status_code == 200


def test_holdout_sheet_retains_failed_cases(tmp_path):
    cases = load_cases("holdout")
    for engine in ("legacy", "sillytavern"):
        (tmp_path / f"{engine}.json").write_text(
            json.dumps(
                {
                    "records": [
                        {
                            "case_id": case.id,
                            "engine": engine,
                            "status": "failed" if index == 0 else "real_model",
                            "reply": "" if index == 0 else "合成模型回应",
                        }
                        for index, case in enumerate(cases)
                    ]
                }
            )
        )
    rows, mapping = holdout_sheet(tmp_path, "sillytavern")
    assert len(rows) == 12 and len(mapping) == 24
    assert all(reply["status"] == "failed" for reply in rows[0]["responses"])
    assert sum(item["available"] for item in mapping.values()) == 22


def test_simple_review_keeps_unrated_dimensions_unknown_and_excludes_engine_mapping(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    case = {"id": "d11-s01", "user": "</script><b>合成</b>", "role": "vera", "history": []}
    mapping = {}
    choices = []
    for i, engine in enumerate(("legacy", "maibot", "sillytavern", "spark-hybrid"), 1):
        code = f"d11-s01-reply-{i}"
        mapping[code] = {"engine": engine, "role": "vera", "available": True}
        choices.append({"code": code, "reply": f"回应 {i}", "status": "delivered"})
    (source / "blind-sheet-v2.json").write_text(json.dumps([case | {"responses": choices}]))
    (source / "blind-key-v2.json").write_text(json.dumps(mapping))
    html, key = tmp_path / "review.html", tmp_path / "key.json"
    export(source, html, key)
    markup = html.read_text()
    assert "spark-hybrid" not in markup and "sillytavern" not in markup
    assert "</script><b>" not in markup
    secret = json.loads(key.read_bytes())
    codes = {value["engine"]: code for code, value in secret["mapping"].items()}
    proof = summarize(
        secret,
        [
            {
                "sheet_id": secret["sheet_id"],
                "ratings": {},
                "cases": {
                    "d11-s01": {"best": codes["maibot"], "worst": "", "severe": [codes["legacy"]]}
                },
            }
        ],
    )
    mai = proof["by_role"]["vera"]["maibot"]
    assert mai["win_rate_excluding_ties"] == 1 and mai["weighted_score_delta"] is None
    assert mai["severe_marks"]["legacy_marked"] == 1
    assert mai["detailed_severe_rates"]["legacy"] is None
    assert proof["by_role"]["vera"]["sillytavern"]["preference"]["unknown"] == 1


class Candidate:
    def __init__(self, role, version, *, ignore_reply=False):
        self.role = role
        self.version = version
        self.started = asyncio.Event()
        self.closed = False
        self.ignore_reply = ignore_reply
        self.cancelled = False

    async def generate(self, request, budget):
        self.started.set()
        if self.ignore_reply:
            try:
                await asyncio.Future()
            finally:
                self.cancelled = True
        assert (request.persona, request.version) == (self.role, self.version)
        completion = await budget.complete(
            request.user, request.make_prompt(False), max_tokens=request.max_tokens
        )
        return GenerationResult(completion)

    async def close(self):
        self.closed = True


def request(user, persona, text):
    return GenerationRequest(
        user,
        persona,
        1,
        f"turn-{user}",
        text,
        frozenset(),
        lambda _structured: [{"role": "user", "content": text}],
        100,
        {},
        False,
        False,
        False,
        "chat",
    )


async def test_engine_reuse_isolates_personas_and_owners_and_uses_budget(tmp_path):
    settings = Settings(_env_file=None, data_dir=Path(tmp_path), model_concurrency=2)
    model = SyntheticModel()
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, model, settings)
        manager = EngineManager(
            {"default": "candidate", "vera": "candidate"}, factories={"candidate": Candidate}
        )
        values = await asyncio.gather(
            manager.generate(request("owner-a", "default", "独立样本甲"), budget),
            manager.generate(request("owner-b", "default", "独立样本乙"), budget),
            manager.generate(request("owner-c", "vera", "独立样本丙"), budget),
        )
        assert [out.completion.text for out in values] == [
            "合成回应 独立样本甲",
            "合成回应 独立样本乙",
            "合成回应 独立样本丙",
        ]
        assert len(manager.instances) == 2
        await manager.generate(replace(request("owner-c", "vera", "新版"), version=2), budget)
        assert len(manager.instances) == 3
        manager.select("default", "legacy")
        assert manager.selection("default")["effective"] == "legacy"
        previous = list(manager.instances.values())
        await manager.close()
        assert all(item.closed for item in previous)


async def test_engine_cancellation_and_timeout_do_not_try_legacy(tmp_path):
    model = SyntheticModel()
    settings = Settings(_env_file=None, data_dir=tmp_path)
    candidate = Candidate("default", 1, ignore_reply=True)
    async with Store.open(":memory:") as store:
        budget = ModelBudget(store, model, settings)
        manager = EngineManager(
            {"default": "candidate"}, factories={"candidate": lambda *_: candidate}
        )
        stop = asyncio.Event()
        task = asyncio.create_task(
            manager.generate(request("a", "default", "取消"), budget, cancel=stop)
        )
        await candidate.started.wait()
        stop.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert candidate.cancelled
        manager.timeout = 0.01
        with pytest.raises(ModelUnavailable, match="timed out"):
            await manager.generate(request("a", "default", "超时"), budget)
        assert not model.calls


async def test_engine_admin_requires_session_confirmation_and_registered_adapter(tmp_path):
    key = "adminkey" * 8
    origin = "http://127.0.0.1:8810"
    async with Store.open(":memory:") as store:
        engine = EngineManager({}, factories={"candidate": Candidate})
        from shutil import copyfile

        role_dir = tmp_path / "roles"
        role_dir.mkdir()
        copyfile(Path("characters/taffy/ace_taffy.json"), role_dir / "ace_taffy.json")
        service = CoreService(
            Settings(_env_file=None, persona_dir=role_dir), store, SyntheticModel(), engines=engine
        )
        app = create_app(service, {"qq": QQ}, admin_key=key)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin
        ) as client:
            reply = await client.post(
                "/v2/admin/login", json={"credential": key}, headers={"Origin": origin}
            )
            headers = {"Origin": origin, "X-CSRF-Token": reply.json()["csrf"]}
            base = {"action": "conversation_engine", "persona": "ace_taffy"}
            for name, expected in (("unregistered", 422), ("candidate", 200), ("legacy", 200)):
                change = base | {"engine": name}
                assert (
                    await client.post("/v2/admin/operations", headers=headers, json=change)
                ).status_code == 409
                confirmation = await client.post(
                    "/v2/admin/confirmation", headers=headers, json=change
                )
                assert (
                    await client.post(
                        "/v2/admin/operations", headers=headers, json=change | confirmation.json()
                    )
                ).status_code == expected
            rows = (await client.get("/v2/admin/personas")).json()
            setting = next(row["conversation_engine"] for row in rows if row["id"] == "ace_taffy")
            assert setting["effective"] == "legacy" and setting["overridden"]
        await service.close()
