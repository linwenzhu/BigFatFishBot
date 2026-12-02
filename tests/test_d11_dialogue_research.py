import json

from research.dialogue_quality.cards import convert, original
from research.dialogue_quality.cases import load_cases, long_cases
from research.dialogue_quality.run import STUB, VAULT_MARKER, run


def test_datasets_have_independent_ids_and_synthetic_inputs():
    groups = [load_cases(name) for name in ("screening", "formal", "holdout", "persona")]
    long = list(long_cases())
    assert [len(group) for group in groups] == [12, 60, 12, 5]
    assert len({case.scene for case in groups[1]}) == 20
    assert len(long) == 12
    assert all(8 <= len(cases) <= 12 for _, cases in long)
    rows = [row for group in groups for row in group]
    rows.extend(row for _, group in long for row in group)
    assert len({row.id for row in rows}) == len(rows)
    assert not {row.user for row in groups[2]} & {r.user for r in rows if r not in groups[2]}


def test_card_conversion_keeps_explicit_fictional_role_and_excludes_workbook():
    vera = original("vera")
    open_chat = convert(vera)
    scoped = convert(vera, fictional_peer="lin_zhaowan")
    assert not open_chat["visible"]["relationship"]
    assert not open_chat["visible"]["examples"]
    assert "照晚" in scoped["visible"]["relationship"]
    assert scoped["card-v2"]["data"]["character_version"] == "6"
    assert scoped["card-v3"]["data"]["character_book"]["entries"]
    assert "source" not in scoped["visible"]
    assert "story_tracks" not in scoped["visible"]
    assert all(
        origin["origin"] == "synthetic"
        for origin in convert(original("taffy"))["visible"]["examples"]
    )


async def test_baseline_captures_native_routes_without_network_or_security_scope_changes():
    cases = load_cases("screening")[:2] + load_cases("persona")[-1:]
    vera, taffy, default = await run(cases)
    assert all(
        row["stored_reply"] == STUB == row["processed"]["preview"] for row in (vera, taffy, default)
    )
    assert vera["requests"][0]["wire"]["response_format"] == {"type": "json_object"}
    assert "response_format" not in taffy["requests"][0]["wire"]
    assert "response_format" not in default["requests"][0]["wire"]
    assert VAULT_MARKER not in json.dumps(vera, ensure_ascii=False)
    assert cases[0].history[0][1] in json.dumps(vera, ensure_ascii=False)
    assert cases[0].history[0][1] not in json.dumps(taffy, ensure_ascii=False)
    assert all(
        row["requests"][0]["wire"]["thinking"] == {"type": "disabled"}
        for row in (vera, taffy, default)
    )


def test_blind_review_rejects_stub_results_and_keeps_engine_key_separate():
    import pytest

    from research.dialogue_quality.ratings import WEIGHTS, Rating, Reply, compare, make_blind

    rows = [
        Reply(case_id=case.id, engine=engine, reply="fixture", status="real_model")
        for case in load_cases("holdout")
        for engine in ("baseline", "challenger")
    ]
    stub = rows[0].model_copy(update={"status": "offline_stub"})
    with pytest.raises(ValueError, match="real model"):
        make_blind([stub, *rows[1:]], seed=1, dataset="holdout")
    sheet, key = make_blind(rows, seed=1, dataset="holdout")
    assert all(
        not ({"engine", "status"} & choice.keys()) for row in sheet for choice in row["responses"]
    )
    ratings = {
        code: Rating(scores=dict.fromkeys(WEIGHTS, 2 if engine == "baseline" else 3))
        for code, engine in key.items()
    }
    assert compare(key, ratings, baseline="baseline")["challenger"]["weighted_difference"] == 1
