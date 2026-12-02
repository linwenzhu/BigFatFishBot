import json
import sqlite3

import httpx
import pytest

from research.dialogue_quality.cards import VERA_PEER_MARKERS, convert, original
from research.dialogue_quality.experiment import PROVIDER, Ledger, application, matrix

TOKEN = "testrelaytoken" * 3
AUTH = {"Authorization": f"Bearer {TOKEN}"}
WIRE = {
    "model": "deepseek-flash",
    "messages": [{"role": "user", "content": "只使用合成测试输入。"}],
    "max_tokens": 100,
}


def test_screening_matrix_and_entire_generic_card():
    result = matrix()
    assert result["planned_final_replies"] == 48
    assert result["max_attempts"] == 108
    assert result["worst_lane_reservations_micros"] == 584_640
    card = original("vera")
    generic = convert(card)
    scoped = convert(card, fictional_peer="lin_zhaowan")
    assert not VERA_PEER_MARKERS.search(json.dumps(generic, ensure_ascii=False))
    assert "照晚" in scoped["card-v2"]["data"]["personality"]
    assert generic["visible"]["character"] == scoped["visible"]["character"]
    assert generic["visible"]["finite_view"]
    with pytest.raises(ValueError, match="专属称呼"):
        convert(card.model_copy(update={"voice": card.voice + "总叫她照晚。"}))


async def test_relay_tracks_stream_usage_tool_limits_and_retry(tmp_path):
    seen = []

    async def ds(request):
        assert str(request.url) == PROVIDER
        assert request.headers["authorization"] == "Bearer isolated-fake-provider-key"
        b = json.loads(request.content)
        assert b["thinking"] == {"type": "disabled"} and b["temperature"] == 0.48
        seen.append(b)
        if b.get("stream"):
            assert b["stream_options"] == {"include_usage": True}
            assert [tool["function"]["name"] for tool in b["tools"]] == ["reply"]
            return httpx.Response(
                200,
                text='data: {"choices":[{"delta":{"content":"公开"}}]}\n\n'
                'data: {"choices":[],"usage":{"prompt_tokens":50,"completion_tokens":20,'
                '"prompt_cache_hit_tokens":10}}\n\ndata: [DONE]\n\n',
            )
        assert b["response_format"]["type"] == "json_object"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"reply": "回复"}'}}],
                "usage": {"prompt_tokens": 39, "completion_tokens": 9},
            },
        )

    ledger_path = tmp_path / "ledger.db"
    async with httpx.AsyncClient(transport=httpx.MockTransport(ds)) as upstream:
        app = application(
            Ledger(ledger_path),
            upstream,
            upstream_key="isolated-fake-provider-key",
            lab_token=TOKEN,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:1"
        ) as local:
            path = "/maibot/d11-s01/v1/chat/completions"
            assert (await local.post(path, json=WIRE)).status_code == 401
            assert (
                await local.post(path, json=WIRE | {"max_tokens": 901}, headers=AUTH)
            ).status_code == 400
            body = WIRE | {
                "stream": True,
                "tools": [
                    {"type": "function", "function": {"name": "reply"}},
                    {"type": "function", "function": {"name": "schedule"}},
                ],
            }
            for _ in range(2):
                stream = await local.post(path, headers=AUTH, json=body)
                assert "公开" in stream.text and "[DONE]" in stream.text
            legacy_path = "/legacy/d11-s01/v1/chat/completions"
            response = await local.post(
                legacy_path, headers=AUTH, json=WIRE | {"response_format": {"type": "json_object"}}
            )
            assert "回复" in response.text
    with sqlite3.connect(ledger_path) as db:
        assert db.execute(
            "select status,prompt,output,cached,retry from calls order by id"
        ).fetchall() == [
            ("ok", 50, 20, 10, 0),
            ("ok", 50, 20, 10, 1),
            ("ok", 39, 9, 0, 0),
        ]
    assert len(seen) == 3


async def test_missing_usage_keeps_cash_reserved_across_restart(tmp_path):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(503))
    ) as upstream:
        path = tmp_path / "ledger.db"
        for expected in (503, 429):
            app = application(
                Ledger(path, max_micros=300),
                upstream,
                upstream_key="isolated-fake-provider-key",
                lab_token=TOKEN,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:1"
            ) as local:
                resp = await local.post(
                    "/legacy/d11-s01/v1/chat/completions", headers=AUTH, json=WIRE
                )
                assert resp.status_code == expected


async def test_approved_ablation_routes_and_separately_scoped_memory(tmp_path):
    from research.dialogue_quality.cases import Case
    from research.dialogue_quality.run import run

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(500))
    ) as upstream:
        for approved, expected in ((False, 404), (True, 500)):
            app = application(
                Ledger(tmp_path / "wallet.db"),
                upstream,
                upstream_key="isolated-fake-provider-key",
                lab_token=TOKEN,
                allow_ablations=approved,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:1"
            ) as local:
                assert (
                    await local.post(
                        "/legacy-director-off/d11-s01/v1/chat/completions", headers=AUTH, json=WIRE
                    )
                ).status_code == 404
                assert (
                    await local.post(
                        "/legacy-director-off/d11-s09/v1/chat/completions", headers=AUTH, json=WIRE
                    )
                ).status_code == expected

    first = Case(
        id="scope-a",
        role="taffy",
        scene="test",
        user="纸风车呢？",
        goal="synthetic",
        memory=("纸风车=珊瑚金色",),
    )
    second = Case(id="scope-b", role="taffy", scene="test", user="纸风车呢？", goal="synthetic")
    rows = await run([first, second])
    assert "珊瑚金色" in json.dumps(rows[0]["requests"], ensure_ascii=False)
    assert "珊瑚金色" not in json.dumps(rows[1]["requests"], ensure_ascii=False)


def test_delivery_replay_rebinds_only_matching_native_message_id():
    from research.dialogue_quality.experiment import replay_tool_targets

    before = {"messages": [{"content": '<message msg_id="old" time="10:10">\n合成消息'}]}
    after = {"messages": [{"content": '<message msg_id="new" time="10:12">\n合成消息'}]}
    streamed = [
        {
            "tool_calls": [
                {"index": 0, "id": "paid", "function": {"name": "reply", "arguments": ""}}
            ]
        },
        {"tool_calls": [{"index": 0, "function": {"arguments": '{"msg_id":"old",'}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": '"chat_anlyze":"沿用原决策"}'}}]},
    ]
    frames = replay_tool_targets(before, after, streamed)
    actual = json.loads(frames[1]["tool_calls"][0]["function"]["arguments"])
    assert actual == {"msg_id": "new", "chat_anlyze": "沿用原决策"}
    assert frames[1]["tool_calls"][0]["id"] == "paid"


def test_human_scores_report_disagreement_and_failure_by_persona():
    from research.dialogue_quality.ratings import WEIGHTS, Rating
    from research.dialogue_quality.round2_report import DATA, paired_statistics

    cells = {
        f"{role}-reply-{index}": {
            "role": role,
            "engine": engine,
            "available": not (role == "vera" and engine == "spark-hybrid"),
        }
        for role in ("vera", "taffy")
        for index, engine in enumerate(DATA, 1)
    }
    readers = [
        {
            code: Rating(
                scores=dict.fromkeys(WEIGHTS, 2 if row["engine"] == "legacy" else rating),
                flags={"severe"} if rating == 3 and row["engine"] == "maibot" else set(),
            )
            for code, row in cells.items()
            if row["available"]
        }
        for rating in (3, 4)
    ]
    report = paired_statistics(cells, readers)
    assert report["by_role"]["vera"]["spark-hybrid"]["failed_pairs"] == 1
    assert report["by_role"]["taffy"]["sillytavern"]["weighted_delta"] == 1.5
    assert report["reviewer_disagreement"]["severe_flag_disagreements"] == 2
