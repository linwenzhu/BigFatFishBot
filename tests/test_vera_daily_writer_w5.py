import argparse
import json
from dataclasses import replace

import httpx
import pytest

from bigfatfish.daily_writing.context import prepare
from bigfatfish.daily_writing.contracts import Fixture, Rejected
from bigfatfish.daily_writing.overlap import copy_indicators
from bigfatfish.daily_writing.skill import (
    FILES,
    RAW,
    W5_VERSION,
    WRITING_VERSION,
    instructions,
    load_bundle,
)
from bigfatfish.daily_writing.writer import diagnose, parse_article
from scripts import vera_daily_writer_w5 as pilot


def test_all_arms_share_the_same_fixture_and_stay_under_limits():
    arms = pilot.make_arms()
    a, b, c, d, e = arms
    assert [arm.code for arm in arms] == list("ABCDE")
    assert len({arm.prepared.messages[1]["content"] for arm in arms}) == 1
    assert a.prepared.messages[0]["content"].startswith(instructions("D") + "\n\n")
    assert b.prepared.prompt_hash == c.prepared.prompt_hash != a.prepared.prompt_hash
    assert d.prepared.prompt_hash == e.prepared.prompt_hash != b.prepared.prompt_hash
    assert d.prepared.messages[0]["content"] == RAW + "\n\n" + pilot.SHORT
    assert sum(arm.reserved for arm in arms) <= pilot.MAX_BUDGET
    assert all(arm.prepared.input_bound <= 12_000 for arm in arms)
    assert pilot.MAX_VISIBLE < pilot.GROSS_OUTPUT <= 2_568


def test_new_full_bundle_preserves_versioned_reference_integrity():
    old, new = load_bundle(), load_bundle(version=W5_VERSION)
    assert set(old) == set(new)
    assert all(new[path] in instructions("D", version=W5_VERSION) for path in FILES)
    assert "三个合成例子" in new["references/literary-craft.md"]
    assert "真实用户" in old["references/fiction-boundary.md"]
    assert "原创对白" in new["references/fiction-boundary.md"]


def test_scope_isolation_for_raw_and_full_and_nonblocking_fiction():
    f = Fixture.model_validate_json(pilot.MATERIAL.read_bytes())
    extra = f.messages[0].model_copy(
        update={"synthetic_user_id": "syn-other", "text": "其他用户专属测试标记"}
    )
    f = f.model_copy(update={"messages": (*f.messages, extra)})
    for version in (None, WRITING_VERSION):
        plan = prepare(f, "D", skill_version=version)
        assert "其他用户专属测试标记" not in str(plan.messages) + str(plan.source_chat)
        assert plan.counts["other_scope"] == 1
        a = parse_article(
            json.dumps(
                {
                    "title": "纸伞",
                    "genre": "短章",
                    "fiction_mode": "fiction",
                    "body": "她想，如果那一把伞有屋檐那么重，自己就能在车站替对方撑一夜。",
                }
            ),
            plan,
        )
        assert a.fiction_mode == "fiction"


def test_copy_indicators_transcript_common_phrases_and_limited_quote():
    source = pilot.make_arms()[0].prepared.source_chat
    transcript = "\n".join(f"21:0{i} 用户：{text}" for i, text in enumerate(source, 1))
    copied = copy_indicators(transcript, source)
    assert copied.verbatim_ratio > 0.75
    assert copied.transcript_line_ratio == 1 and copied.longest_match >= 12
    assert set(diagnose(transcript, source)) == {"verbatim_overlap", "transcript_format"}
    excerpt = source[0]
    revision = (
        f"纸伞\n她想起对方的那句话，「{excerpt}」声音又随着风被卷走了。"
        "她没回答，只沿着河岸把三枚硬币放回口袋。后来，路灯亮过一段没有人的石阶。"
        "风顺着拐角起来，她便侧了侧伞柄，留出身旁够一个人站的地方。"
    )
    short = copy_indicators(revision, source + ("纸伞", "对方"), title="纸伞")
    assert 0 < short.verbatim_ratio < 0.45
    assert not short.flags()
    transformed = copy_indicators(
        "如果动车晚一点，她可以把借来的伞当成半扇门，让搭档和自己各站在一边。",
        source,
    )
    assert transformed.verbatim_ratio == 0 and transformed.longest_match == 0


@pytest.mark.parametrize("endpoint", [pilot.KIMI, pilot.MISTRAL])
async def test_one_post_for_each_wire_protocol(endpoint):
    calls = []
    arm = next(a for a in pilot.make_arms() if a.endpoint == endpoint)

    def route(request):
        calls.append(request)
        return httpx.Response(200, json=reply(endpoint))

    result = await pilot.fetch_once(arm, "fixture", transport=httpx.MockTransport(route))
    (request,) = calls
    payload = json.loads(request.content)
    assert str(request.url) == endpoint.url
    assert payload[endpoint.token_field] == pilot.GROSS_OUTPUT
    assert payload["stream"] is False and "tools" not in payload
    assert payload["response_format"] == {"type": "json_object"}
    assert result.finish_reason == "stop"
    assert "DO_NOT_PERSIST" not in result.text


def reply(endpoint):
    article = json.dumps(dict(title="纸伞", genre="随笔", fiction_mode="mixed", body="灯亮了。"))
    return {
        "model": endpoint.model,
        "choices": [
            {
                "finish_reason": "stop",
                "message": {
                    "content": [
                        {"type": "thinking", "text": "DO_NOT_PERSIST"},
                        {"type": "text", "text": article},
                    ]
                },
            }
        ],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 120,
            "completion_tokens_details": {"reasoning_tokens": 20},
        },
    }


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("redirect", "redirect"),
        ("rate", "http_429"),
        ("timeout", "timeout"),
        ("unknown_model", "unexpected_model_identity"),
        ("billed_model", "unexpected_billed_model"),
        ("fallback", "gateway_modified_response"),
        ("repair", "gateway_modified_response"),
        ("missing_usage", "missing_usage"),
        ("bad_usage", "invalid_usage"),
    ],
)
async def test_mistral_failures_have_a_single_outbound_attempt(fault, reason):
    calls = []
    arm = pilot.make_arms()[2]

    def route(request):
        calls.append(request)
        payload = reply(arm.endpoint)
        if fault == "redirect":
            return httpx.Response(307, headers={"location": "https://example.invalid"})
        if fault == "rate":
            return httpx.Response(429)
        if fault == "timeout":
            raise httpx.ReadTimeout("synthetic")
        if fault == "unknown_model":
            payload["model"] = "unknown"
        if fault == "billed_model":
            return httpx.Response(200, json=payload, headers={"X-Aihubmix-Model": "unknown"})
        if fault == "fallback":
            return httpx.Response(200, json=payload, headers={"X-Aihubmix-Fallback": "true"})
        if fault == "repair":
            return httpx.Response(200, json=payload, headers={"X-JSON-Repaired": "true"})
        if fault == "missing_usage":
            payload.pop("usage")
        if fault == "bad_usage":
            payload["usage"]["completion_tokens"] = -1
        return httpx.Response(200, json=payload)

    with pytest.raises(Rejected, match=reason):
        await pilot.fetch_once(arm, "fixture", transport=httpx.MockTransport(route))
    assert len(calls) == 1


def test_response_reports_truncation_for_the_budget_ledger():
    payload = reply(pilot.MISTRAL)
    payload["choices"][0]["finish_reason"] = "length"
    completion = pilot.parse_response(httpx.Response(200, json=payload), pilot.MISTRAL)
    assert completion.finish_reason == "length"
    assert completion.completion_tokens == 120
    assert not completion.text


def test_mistral_uses_the_gateway_model_when_body_model_is_absent():
    payload = reply(pilot.MISTRAL)
    payload.pop("model")
    response = httpx.Response(200, json=payload, headers={"X-Aihubmix-Model": pilot.MISTRAL.model})
    assert pilot.parse_response(response, pilot.MISTRAL).model_version == pilot.MISTRAL.model


async def test_invalid_visible_count_keeps_unscored_article_outside_the_blind_read(
    tmp_path, monkeypatch
):
    original = pilot.parse_response

    def parse_without_reasoning_count(response, endpoint):
        result = original(response, endpoint)
        return replace(result, completion_tokens=pilot.MAX_VISIBLE + 1, reasoning_tokens=None)

    monkeypatch.setattr(pilot, "parse_response", parse_without_reasoning_count)
    directory = tmp_path / "pilot"
    args = argparse.Namespace(live=False, output=directory)
    assert await pilot.execute(pilot.make_arms(), args) == 1
    article = json.loads((directory / "C-unscored-article.json").read_text())
    ledger = json.loads((directory / "C.json").read_text())
    assert ledger["reason"] == "visible_output_limit_unverified_or_exceeded"
    assert ledger["article"] is None
    assert article["title"] not in (directory / "anonymous.md").read_text()


async def test_mock_artifact_is_blind_and_separate(tmp_path):
    directory = tmp_path / "pilot"
    args = argparse.Namespace(live=False, output=directory)
    assert await pilot.execute(pilot.make_arms(), args) == 0
    anon = (directory / "anonymous.md").read_text()
    private = json.loads((directory / "private-mapping.json").read_text())
    assert "HTTP Mock" in anon and "mistral" not in anon and "kimi" not in anon
    assert len(private) == 5
    assert set(private.values()) == set("ABCDE")
    assert not (directory.stat().st_mode & 0o077)
    for arm in private.values():
        assert json.loads((directory / f"{arm}.json").read_text())["status"] == "done"
    with pytest.raises(FileExistsError):
        await pilot.execute(pilot.make_arms(), args)


async def test_real_mode_requires_permission_exact_fixture_budget_and_dedicated_keys(
    tmp_path, monkeypatch
):
    args = argparse.Namespace(
        live=True,
        output=tmp_path / "live",
        budget_micros=100_000,
        approve_paid=False,
        confirm_rates_and_gateway=False,
    )
    arms = pilot.make_arms()
    with pytest.raises(Rejected, match="missing_paid"):
        await pilot.execute(arms, args)
    args.approve_paid = args.confirm_rates_and_gateway = True
    args.budget_micros = 1
    with pytest.raises(Rejected, match="budget"):
        await pilot.execute(arms, args)
    args.budget_micros = 100_000
    monkeypatch.delenv("AIHUBMIX_API_KEY", raising=False)
    monkeypatch.delenv("W5_KIMI_API_KEY", raising=False)
    with pytest.raises(Rejected, match="credentials"):
        await pilot.execute(arms, args)
    changed = [replace(arms[0], code="X"), *arms[1:]]
    with pytest.raises(Rejected, match="unverified_fixture_or_plan"):
        await pilot.execute(changed, args)
    assert not args.output.exists()
