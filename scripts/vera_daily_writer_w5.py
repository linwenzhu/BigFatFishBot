#!/usr/bin/env python3
"""Run the five-arm synthetic pilot, or prepare and exercise it offline."""

import argparse
import asyncio
import json
import os
import random
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from time import monotonic

import httpx

from bigfatfish.budget import model_input_bound
from bigfatfish.daily_writing.context import Prepared, canonical, prepare
from bigfatfish.daily_writing.contracts import Fixture, Rejected
from bigfatfish.daily_writing.overlap import copy_indicators
from bigfatfish.daily_writing.skill import LEGACY_VERSION, WRITING_VERSION, digest
from bigfatfish.daily_writing.writer import parse_article
from bigfatfish.files import atomic_write
from bigfatfish.model import Completion, ModelRates
from bigfatfish.providers.kimi import STANDARD_RATES
from bigfatfish.settings import KIMI_OFFICIAL, KIMI_STANDARD

MATERIAL = Path(__file__).resolve().parents[1] / "research/dialogue_quality/w5/material.json"
MATERIAL_HASH = "90c2cde9ed9fbd70425117ea9c03609ea3dfac84f7f760c197d710aa0ef8e5f8"
MAX_INPUT = 12_000
MAX_VISIBLE = 256
GROSS_OUTPUT = MAX_VISIBLE + 768
MAX_BUDGET = 100_000
SHORT = "本次对照请写成约120–220汉字的完整短章，留出 JSON 格式空间。"


@dataclass(frozen=True)
class Endpoint:
    url: str
    model: str
    key_var: str
    token_field: str
    rates: ModelRates


KIMI = Endpoint(
    KIMI_OFFICIAL + "/chat/completions",
    KIMI_STANDARD,
    "W5_KIMI_API_KEY",
    "max_completion_tokens",
    STANDARD_RATES,
)
KIMI_CHINA = Endpoint(
    "https://api.moonshot.cn/v1/chat/completions",
    KIMI_STANDARD,
    "W5_KIMI_API_KEY",
    "max_tokens",
    ModelRates(2_080_000, 10_880_000, 208_000, 2_080_000),
)
MISTRAL = Endpoint(
    "https://aihubmix.com/v1/chat/completions",
    "mistral-large-4-0",
    "AIHUBMIX_API_KEY",
    "max_tokens",
    ModelRates(1_360_000, 4_180_000, 139_900, 1_360_000),
)


@dataclass(frozen=True)
class Arm:
    code: str
    endpoint: Endpoint
    version: str | None
    prepared: Prepared

    @property
    def reserved(self):
        return self.endpoint.rates.cost(self.prepared.input_bound, GROSS_OUTPUT)


def make_arms(kimi=KIMI):
    raw = MATERIAL.read_bytes()
    if digest(raw) != MATERIAL_HASH:
        raise Rejected("fixture_digest_mismatch")
    fixture = Fixture.model_validate_json(raw)
    arms = []
    for code, endpoint, version in (
        ("A", kimi, LEGACY_VERSION),
        ("B", kimi, WRITING_VERSION),
        ("C", MISTRAL, WRITING_VERSION),
        ("D", kimi, None),
        ("E", MISTRAL, None),
    ):
        prepared = prepare(
            fixture, "D" if version else "A", input_limit=MAX_INPUT, skill_version=version
        )
        if prepared.skip:
            raise Rejected("fixture_unavailable")
        system, material = prepared.messages
        messages = ({**system, "content": system["content"] + "\n\n" + SHORT}, material)
        bound = model_input_bound(messages, {})
        if bound > MAX_INPUT:
            raise Rejected("input_over_budget")
        prepared = replace(
            prepared,
            messages=messages,
            input_bound=bound,
            prompt_hash=digest(canonical(messages).encode()),
        )
        arms.append(Arm(code, endpoint, version, prepared))
    return arms


def header_set(response, key):
    return response.headers.get(key, "").lower() not in {"", "false", "0"}


def require_count(value):
    if type(value) is not int or value < 0:
        raise Rejected("invalid_usage")
    return value


def optional_count(details, key):
    value = details.get(key)
    return require_count(value) if value is not None else None


def visible_text(value):
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        raise Rejected("invalid_content")
    segments = []
    for chunk in value:
        if not isinstance(chunk, dict):
            raise Rejected("invalid_content")
        if chunk.get("type") in {"thinking", "reasoning"}:
            continue
        if chunk.get("type") != "text" or not isinstance(chunk.get("text"), str):
            raise Rejected("invalid_content")
        segments.append(chunk["text"])
    return "".join(segments)


def parse_response(response, endpoint):
    if response.status_code != 200:
        raise Rejected("redirect" if response.is_redirect else f"http_{response.status_code}")
    if endpoint == MISTRAL and (
        header_set(response, "x-aihubmix-fallback") or header_set(response, "x-json-repaired")
    ):
        raise Rejected("gateway_modified_response")
    billed_model = response.headers.get("x-aihubmix-model")
    if billed_model is not None and billed_model != endpoint.model:
        raise Rejected("unexpected_billed_model")
    result = response.json()
    # AIHubMix identifies the model that served and billed the request in this header.
    verified_gateway_model = endpoint == MISTRAL and billed_model == endpoint.model
    if not verified_gateway_model and result.get("model") != endpoint.model:
        raise Rejected("unexpected_model_identity")
    choices = result.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise Rejected("unexpected_choice_count")
    choice = choices[0]
    message = choice["message"]
    if message.get("tool_calls") or message.get("function_call"):
        raise Rejected("unexpected_tools")
    usage = result.get("usage")
    if not isinstance(usage, dict) or not usage:
        raise Rejected("missing_usage")
    prompt, output = (
        require_count(usage.get(key)) for key in ("prompt_tokens", "completion_tokens")
    )
    if not prompt or not output or usage.get("total_tokens", prompt + output) != prompt + output:
        raise Rejected("invalid_usage")
    prompt_details = usage.get("prompt_tokens_details") or {}
    output_details = usage.get("completion_tokens_details") or {}
    cache = optional_count(prompt_details, "cached_tokens")
    written = optional_count(prompt_details, "cache_write_tokens")
    reason = optional_count(output_details, "reasoning_tokens")
    if (cache or 0) + (written or 0) > prompt or (reason or 0) > output:
        raise Rejected("invalid_usage")
    finish = choice.get("finish_reason")
    if finish not in ("stop", "length", "content_filter", "tool_calls", "function_call"):
        raise Rejected("unexpected_finish")
    return Completion(
        visible_text(message.get("content")) if finish == "stop" else "",
        prompt,
        output,
        cached_input_tokens=cache,
        cache_write_tokens=written,
        reasoning_tokens=reason,
        model_version=endpoint.model,
        finish_reason=finish,
    )


async def fetch_once(arm, key, *, transport=None, proxy=None):
    endpoint = arm.endpoint
    body = {
        "model": endpoint.model,
        "messages": list(arm.prepared.messages),
        endpoint.token_field: GROSS_OUTPUT,
        "reasoning_effort": "low",
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    submitted = False

    async def restrict(request):
        nonlocal submitted
        if submitted or request.method != "POST" or str(request.url) != endpoint.url:
            raise Rejected("egress_blocked")
        if json.loads(request.content) != body:
            raise Rejected("egress_payload_changed")
        submitted = True

    async with httpx.AsyncClient(
        transport=transport if transport is not None else httpx.AsyncHTTPTransport(retries=0),
        proxy=proxy if transport is None else None,
        follow_redirects=False,
        trust_env=False,
        timeout=90,
        event_hooks={"request": [restrict]},
    ) as client:
        try:
            async with asyncio.timeout(95):
                result = await client.post(
                    endpoint.url, headers={"Authorization": f"Bearer {key}"}, json=body
                )
            return parse_response(result, endpoint)
        except (TimeoutError, httpx.TimeoutException) as error:
            raise Rejected("timeout") from error
        except httpx.TransportError as error:
            raise Rejected("transport_error") from error
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError) as error:
            raise Rejected("invalid_response") from error


def report_plan(arms):
    return [
        {
            "arm": arm.code,
            "model": arm.endpoint.model,
            "version": arm.version,
            "prompt_hash": arm.prepared.prompt_hash,
            "input_bound": arm.prepared.input_bound,
            "visible_cap": MAX_VISIBLE,
            "gross_output_cap": GROSS_OUTPUT,
            "reserved_usd_micros": arm.reserved,
        }
        for arm in arms
    ]


def verified_credentials(arms, args):
    if not args.approve_paid or not args.confirm_rates_and_gateway:
        raise Rejected("missing_paid_or_gateway_confirmation")
    if (
        not 1 <= args.budget_micros <= MAX_BUDGET
        or sum(arm.reserved for arm in arms) > args.budget_micros
    ):
        raise Rejected("batch_budget_exceeded")
    keys = {
        endpoint: os.environ.get(endpoint.key_var, "").strip()
        for endpoint in (arms[0].endpoint, MISTRAL)
    }
    if not all(keys.values()):
        raise Rejected("missing_dedicated_credentials")
    return keys


def mock_transport(arm):
    # Authored fixtures exercise output handling. They are never model samples.
    fixture = {
        "A": (
            "电车还有七分钟",
            "随笔",
            "mixed",
            "\n".join(
                f"{'用户' if i % 2 == 0 else '助手'}：{text}"
                for i, text in enumerate(arm.prepared.source_chat)
            ),
        ),
        "B": (
            "一只手套",
            "随笔",
            "mixed",
            "她把那只落下的手套推进抽屉。关到一半，她又捏着抽屉边拉开了一指。明天人来了，不必开口问就看得见。下楼时她握着那把容易翻过去的伞，留意了一下风从哪边来。",
        ),
        "C": (
            "借来的屋檐",
            "短篇",
            "fiction",
            "如果把那个人写进故事，她会给车站的屋檐加上一节。风沿玻璃弯过去，半只手套压在看不见的桌角。她在稿纸上又画一节。这样，明天那个人进门以前，已经有一处是替对方留出来的。",
        ),
        "D": (
            "蓝伞",
            "短章",
            "mixed",
            "散场以后，蓝伞在她手里。那个人说，明天还来。她回到琴房，把你落下的手套收进抽屉，推上以前想了想，找出纸来垫在底下。它本来就该有一个放的地方。",
        ),
        "E": (
            "明天见",
            "散文",
            "mixed",
            "电车要走了，她没马上合起伞。琴房那只手套已经在抽屉里了。她摸了摸自己的口袋，里面两只手套团在一起。上车时她才把它们分开，给其中一只腾了个位置。",
        ),
    }[arm.code]
    title, genre, fiction_mode, body = fixture
    text = canonical(dict(title=title, genre=genre, fiction_mode=fiction_mode, body=body))

    def reply(_request):
        content = (
            text
            if arm.endpoint == KIMI
            else [
                {"type": "thinking", "text": "mock reasoning is discarded"},
                {"type": "text", "text": text},
            ]
        )
        return httpx.Response(
            200,
            json={
                "model": arm.endpoint.model,
                "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 130,
                    "completion_tokens_details": {"reasoning_tokens": 30},
                },
            },
        )

    return httpx.MockTransport(reply)


def blind_summary(works, *, mock):
    status = (
        "人工合成的 HTTP Mock 固定样稿。无真实模型请求，不能评价模型表现。"
        if mock
        else "外部模型输出。组别映射在独立文件。"
    )
    content = [f"# 五组文学对照 · 匿名读本\n\n{status}"]
    for entry in works:
        if entry["article"]:
            a = entry["article"]
            content.append(f"## {entry['label']} · {a['title']}\n\n{a['body']}")
        else:
            content.append(f"## {entry['label']}\n\n本组未产生合格作品。")
    content.append(
        "## 盲评\n\n文学完成度、自然中文、人物口吻、情感洞察、素材加工、合理虚构、"
        "事实边界、结构、复制克制各 0–5 分，满分 45。先阅读并评分，再对照组别。"
    )
    return "\n\n".join(content) + "\n"


async def execute(arms, args):
    real = args.live
    kimi = next((arm.endpoint for arm in arms if arm.endpoint != MISTRAL), arms[0].endpoint)
    expected_arms = make_arms(kimi)
    if real and list(arms) != [arm for arm in expected_arms if arm.code in {a.code for a in arms}]:
        raise Rejected("unverified_fixture_or_plan")
    keys = verified_credentials(arms, args) if real else {}
    folder = args.output
    folder.mkdir(mode=0o700)
    entries = []
    order = list(arms)
    random.SystemRandom().shuffle(order)
    mapping = {f"作品 {index}": arm.code for index, arm in enumerate(order, 1)}
    labels = {code: label for label, code in mapping.items()}
    atomic_write(folder / "private-mapping.json", canonical(mapping) + "\n")
    atomic_write(folder / "plan.json", canonical(report_plan(arms)) + "\n")
    for arm in arms:
        label, reserved = labels[arm.code], arm.reserved
        start = monotonic()
        entry = {
            "label": label,
            "status": "reserved",
            "reserved_usd_micros": reserved,
            "actual_usd_micros": None,
            "article": None,
        }
        ledger = folder / f"{arm.code}.json"
        atomic_write(ledger, canonical(entry) + "\n")
        result = None
        try:
            result = await fetch_once(
                arm,
                keys[arm.endpoint] if real else "synthetic",
                transport=None if real else mock_transport(arm),
                proxy=(
                    os.environ.get("W5_MISTRAL_PROXY")
                    if real and arm.endpoint == MISTRAL
                    else None
                ),
            )
            actual = arm.endpoint.rates.cost(
                result.prompt_tokens,
                result.completion_tokens,
                cached=result.cached_input_tokens,
                write=result.cache_write_tokens,
            )
            entry.update(
                actual_usd_micros=actual,
                model=result.model_version,
                input=result.prompt_tokens,
                output=result.completion_tokens,
                reasoning=result.reasoning_tokens,
                cached=result.cached_input_tokens,
                cache_write=result.cache_write_tokens,
                finish_reason=result.finish_reason,
            )
            if (
                result.prompt_tokens > arm.prepared.input_bound
                or result.completion_tokens > GROSS_OUTPUT
                or actual > reserved
            ):
                raise Rejected("usage_exceeds_reservation")
            if result.finish_reason != "stop":
                raise Rejected(
                    "truncated" if result.finish_reason == "length" else "unexpected_finish"
                )
            a = parse_article(result.text, arm.prepared)
            if result.completion_tokens - (result.reasoning_tokens or 0) > MAX_VISIBLE:
                if result.reasoning_tokens is None:
                    atomic_write(
                        folder / f"{arm.code}-unscored-article.json",
                        canonical(a.model_dump(mode="json")) + "\n",
                    )
                raise Rejected("visible_output_limit_unverified_or_exceeded")
            entry.update(
                status="done",
                article=a.model_dump(mode="json"),
                overlap=asdict(copy_indicators(a.body, arm.prepared.source_chat, title=a.title)),
            )
        except Rejected as error:
            entry.update(status="failed", reason=str(error))
        finally:
            entry["ms"] = round((monotonic() - start) * 1_000)
            atomic_write(ledger, canonical(entry) + "\n")
        entries.append(entry)
        atomic_write(
            folder / "anonymous.md",
            blind_summary(sorted(entries, key=lambda e: e["label"]), mock=not real),
        )
        if real and entry["status"] != "done":
            break
    print(
        canonical(
            {
                "mode": "paid" if real else "http_mock",
                "attempted": len(entries),
                "external_attempts": len(entries) if real else 0,
                "finished": sum(e["status"] == "done" for e in entries),
            }
        )
    )
    return 0 if all(e["status"] == "done" for e in entries) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true")
    mode.add_argument("--live", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--approve-paid", action="store_true")
    parser.add_argument("--confirm-rates-and-gateway", action="store_true")
    parser.add_argument("--budget-micros", type=int, default=0)
    parser.add_argument(
        "--kimi-china",
        action="store_true",
        help="use api.moonshot.cn instead of api.moonshot.ai",
    )
    parser.add_argument("--arms", help="comma-separated subset, e.g. C,D,E")
    args = parser.parse_args()
    try:
        arms = make_arms(KIMI_CHINA if args.kimi_china else KIMI)
        if args.arms:
            selected = {item.strip().upper() for item in args.arms.split(",") if item.strip()}
            arms = tuple(arm for arm in arms if arm.code in selected)
        if not (args.mock or args.live):
            print(json.dumps(report_plan(arms), indent=2))
            return 0
        if not args.output:
            raise Rejected("fresh_output_directory_required")
        return asyncio.run(execute(arms, args))
    except (Rejected, OSError) as error:
        print(str(error) if isinstance(error, Rejected) else "local_output_error", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
