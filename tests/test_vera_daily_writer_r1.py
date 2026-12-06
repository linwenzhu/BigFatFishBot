import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from bigfatfish.daily_writing.contracts import Rejected
from bigfatfish.daily_writing.skill import COMMON, instructions
from bigfatfish.daily_writing.writer import Ledger, write_once
from bigfatfish.providers.kimi import Kimi, kimi_consent_scope
from bigfatfish.settings import KIMI_STANDARD, Settings
from scripts import vera_daily_writer_r1 as r1

PACKET = {
    "target_date": "2026-12-06",
    "timezone": "Asia/Shanghai",
    "character_visible_profile": {"source_id": "role", "name": "合成角色"},
    "day_chat": [
        {"source_id": "u-1", "speaker": "user", "text": "（只用于离线验收）"},
        {"source_id": "v-1", "speaker": "assistant", "text": "（合成回复）"},
    ],
}


def test_a_and_d_have_identical_material_and_shared_rules():
    a, d = r1.plans(PACKET)
    assert a.messages[1] == d.messages[1]
    assert a.messages[0]["content"] == COMMON == instructions("A")
    assert d.messages[0]["content"] == instructions("D")
    assert d.messages[0]["content"].startswith(COMMON + "\n\n")
    assert a.article_id != d.article_id
    costs = [r1.RATES.cost(p.input_bound, r1.OUTPUT) for p in (a, d)]
    assert sum(costs) < r1.BUDGET
    assert 2 * r1.RATES.cost(24_000, 2_568) == 973_248


@pytest.mark.parametrize(
    "state,store,role,scope",
    [
        ("blocked", 1, r1.ROLE_ID, r1.ENDPOINT),
        ("allowed", 0, r1.ROLE_ID, r1.ENDPOINT),
        ("allowed", 1, "default", r1.ENDPOINT),
        ("allowed", 1, r1.ROLE_ID, "https://api.moonshot.ai/v1"),
    ],
)
def test_wrong_scope_and_retracted_consent_reject(state, store, role, scope):
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE users(id TEXT,state TEXT,consent INTEGER);
            CREATE TABLE persona_selection(user_id TEXT,persona_id TEXT);
            CREATE TABLE data_generation(user_id TEXT,revision TEXT);
            CREATE TABLE model_consent(user_id TEXT,scope TEXT);
        """)
        db.execute("INSERT INTO users VALUES('synthetic',?,?)", (state, store))
        db.execute("INSERT INTO persona_selection VALUES('synthetic',?)", (role,))
        db.execute("INSERT INTO model_consent VALUES('synthetic',?)", (kimi_consent_scope(scope),))
        with pytest.raises(Rejected, match="production_consent_or_scope_changed"):
            r1.consent(db, "synthetic")


async def test_unapproved_execution_never_reads_local_data(tmp_path, monkeypatch):
    def unauthorized(*_):
        pytest.fail("read happened before approval")

    monkeypatch.setattr(r1, "capture", unauthorized)
    for egress, budget in ((False, r1.BUDGET), (True, None), (True, r1.BUDGET - 1)):
        args = SimpleNamespace(
            authorize_literary_egress=egress,
            approve_cny_micros=budget,
            state=tmp_path / "forbidden",
            out=tmp_path / "forbidden-out",
        )
        with pytest.raises(Rejected, match="explicit_literary_consent"):
            await r1.execute(args)
    assert not list(tmp_path.iterdir())


async def test_china_kimi_mock_sends_exactly_two_requests(tmp_path):
    gate = r1.PairGate()
    observed = []

    async def receive(request):
        observed.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "fixture",
                "model": KIMI_STANDARD,
                "created": 1,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": '{"title":"合成","genre":"短文","fiction_mode":"mixed","body":"占位。"}',
                        },
                    }
                ],
                "usage": {"prompt_tokens": 320, "completion_tokens": 40, "total_tokens": 360},
            },
        )

    settings = Settings(
        _env_file=None,
        kimi_api_key=SecretStr("fake"),
        kimi_base_url=r1.ENDPOINT,
        kimi_api_flavor="compatible",
        kimi_model=KIMI_STANDARD,
        kimi_compatible_token_field="max_tokens",
        kimi_compatible_json_mode=True,
        kimi_reasoning_effort="low",
        kimi_reasoning_reserve=768,
        kimi_input_price_micros_per_million=2_000_000,
        kimi_output_price_micros_per_million=10_000_000,
        kimi_cached_input_price_micros_per_million=200_000,
        kimi_cache_write_price_micros_per_million=2_000_000,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(receive), event_hooks={"request": [gate.verify]}
    ) as http:
        model = Kimi(settings, http=http)
        ledger = Ledger(tmp_path / "attempts.sqlite3", r1.BUDGET, paid=True)
        first, second = r1.plans(PACKET)
        for item in (first, second):
            gate.active = True
            result = await write_once(item, model, ledger, rates=r1.RATES, output_bound=r1.OUTPUT)
            assert result.article is not None
        with pytest.raises(Rejected, match="duplicate_article"):
            await write_once(first, model, ledger, rates=r1.RATES, output_bound=r1.OUTPUT)
        gate.active = True
        with pytest.raises(Rejected, match="unexpected_http_attempt"):
            await gate.verify(httpx.Request("POST", r1.ENDPOINT + "/chat/completions"))
    assert len(observed) == gate.total == 2
    assert observed[0]["messages"][1] == observed[1]["messages"][1]
    assert {k: v for k, v in observed[0].items() if k != "messages"} == {
        k: v for k, v in observed[1].items() if k != "messages"
    }
