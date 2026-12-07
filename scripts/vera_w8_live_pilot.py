#!/usr/bin/env python3
"""One-off W8 live pilot: 4 approved paid posts on synthetic chat only."""

import asyncio
import json
import os
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx

from bigfatfish.budget import model_input_bound
from bigfatfish.daily_writing.context import prepare
from bigfatfish.daily_writing.contracts import Material, Message, Rejected, WritingInput
from bigfatfish.daily_writing.literary import (
    PROMPT as EXTRACT_PROMPT,
)
from bigfatfish.daily_writing.literary import (
    LiteraryMaterialExtractor,
)
from bigfatfish.daily_writing.literary import (
    validate as validate_literary,
)
from bigfatfish.daily_writing.memory_source import MemoryEvidence
from bigfatfish.daily_writing.provider import WritingProvider
from bigfatfish.daily_writing.skill import WRITING_VERSION
from bigfatfish.daily_writing.writer import parse_article
from bigfatfish.settings import Settings

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "research/dialogue_quality/w8/cases.json"
CAP = 1_200_000
KIMI_URL = "https://api.moonshot.cn/v1/chat/completions"
DS_URL = "https://api.deepseek.com/v1/chat/completions"
KIMI_IN, KIMI_OUT, KIMI_CACHE = 13_000_000, 68_000_000, 1_300_000
DS_IN, DS_OUT = 2_000_000, 8_000_000
SYN = "syn-w8"
PERSONA = "shen_jianwei"
VERSION = 13
ZONE = "Asia/Shanghai"


def cost(usage, rates):
    prompt = int(usage.get("prompt_tokens") or 0)
    output = int(usage.get("completion_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0)
    return (prompt * rates[0] + output * rates[1] - cached * rates[2]) // 1_000_000


def read_keys():
    env = {}
    for line in (Path.home() / "Library/Application Support/BigFatFishBot-D14/3614b03/state/core.env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k] = v.strip().strip('"')
    ext_cfg = json.loads((Path.home() / "Library/Application Support/BigFatFishBot-D16/writing/literary-extractor.json").read_text())
    return env["KIMI_API_KEY"], Path(ext_cfg["connection"]["api_key_file"]).read_text().strip()


async def post(client, url, key, body):
    response = await client.post(url, headers={"Authorization": f"Bearer {key}"}, json=body)
    if response.status_code != 200:
        raise Rejected(f"http_{response.status_code}")
    data = response.json()
    if not isinstance(data, dict) or not data.get("choices"):
        raise Rejected("invalid_response")
    choice = data["choices"][0]
    if choice.get("finish_reason") != "stop":
        raise Rejected("truncated_or_incomplete")
    content = choice["message"].get("content")
    if not isinstance(content, str) or not content.strip():
        raise Rejected("empty_completion")
    usage = data.get("usage")
    if not isinstance(usage, dict) or not usage.get("prompt_tokens") or not usage.get("completion_tokens"):
        raise Rejected("missing_usage")
    return data


def role_material(start, text):
    return Material(channel="qq", synthetic_user_id=SYN, persona_id=PERSONA, persona_version=VERSION,
                    source_id="role", observed_at=start, knowledge="known", visibility="vera", text=text)


def fixture(messages, role, target):
    return WritingInput(channel="qq", synthetic_user_id=SYN, persona_id=PERSONA, persona_version=VERSION,
                        case_id="syn-w8", target_date=target, timezone=ZONE,
                        messages=tuple(messages), character_visible_profile=role)


def build_chat(case):
    base = datetime.combine(date(2026, 12, 7), time(19, 0), timezone(timedelta(hours=8)))
    rows = []
    for index, (_, vera, user) in enumerate(case["turns"]):
        rows.append(Message(channel="qq", synthetic_user_id=SYN, persona_id=PERSONA, persona_version=VERSION,
                            message_id=f"m{index}a", timestamp=base + timedelta(minutes=index * 3),
                            order=index * 2, role="assistant", status="delivered", text=vera))
        rows.append(Message(channel="qq", synthetic_user_id=SYN, persona_id=PERSONA, persona_version=VERSION,
                            message_id=f"m{index}b", timestamp=base + timedelta(minutes=index * 3, seconds=20),
                            order=index * 2 + 1, role="user", status="received", text=user))
    return rows


async def main():
    out = Path(sys.argv[1])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    case_file = json.loads(CASES.read_text())
    case = next(item for item in case_file["cases"] if item["id"] == "rehearsal-and-joke")
    kimi_key, ds_key = read_keys()
    core_env = Path.home() / "Library/Application Support/BigFatFishBot-D16/releases/3e7e2a2d/state/core.env"
    extractor_file = Path.home() / "Library/Application Support/BigFatFishBot-D16/writing/literary-extractor.json"
    settings = Settings(_env_file=core_env, daily_writing_extractor_file=extractor_file)
    extractor = LiteraryMaterialExtractor(WritingProvider(settings))
    extractor_profile, _ = extractor.config()
    roles = role_material(datetime.combine(date(2026, 12, 7), time.min, timezone(timedelta(hours=8))), case_file["persona"])
    target = date(2026, 12, 7)
    chat_fixture = fixture(build_chat(case), roles, target)
    chat_prepared = prepare(chat_fixture, "D", skill_version=WRITING_VERSION, narration="third")
    memory_records = [MemoryEvidence(f"memory-{i}", item["summary"], item["category"], VERSION, False).packet()
                      for i, item in enumerate(case["memory_candidates"])]
    memory_fixture = fixture((), roles, target)
    memory_prepared = prepare(memory_fixture, "D", skill_version=WRITING_VERSION, narration="third",
                              evidence=("memory", {"records": memory_records}, frozenset(r["id"] for r in memory_records)))
    exchanges = [{"id": f"chat-{i}", "speaker": item.role, "text": item.text} for i, item in enumerate(build_chat(case))]
    extract_messages = [
        {"role": "system", "content": EXTRACT_PROMPT},
        {"role": "user", "content": json.dumps({"character": case_file["persona"], "day": "2026-12-07",
            "cutoff": 1796572800, "exchanges": exchanges}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))},
    ]
    extract_bound = model_input_bound(extract_messages, {})
    preflight = {"chat_bound": chat_prepared.input_bound, "memory_bound": memory_prepared.input_bound,
                 "extract_bound": extract_bound, "extractor": extractor_profile.name,
                 "model": extractor_profile.model_id,
                 "conservative_cap_micro_cny": CAP,
                 "estimated_upper": (chat_prepared.input_bound + memory_prepared.input_bound) * KIMI_IN // 1_000_000
                 + 2 * 2568 * KIMI_OUT // 1_000_000 + extract_bound * DS_IN // 1_000_000
                 + 1200 * DS_OUT // 1_000_000 + 2568 * KIMI_OUT // 1_000_000}
    print(json.dumps(preflight, ensure_ascii=False))
    if "--dry-run" in sys.argv:
        (out / "preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=2))
        return
    results = []
    used = 0

    def save():
        (out / "results.json").write_text(json.dumps({"actual_micro_cny": used, "results": results}, ensure_ascii=False, indent=2))
        os.chmod(out / "results.json", 0o600)

    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=0), follow_redirects=False,
                                 trust_env=False, timeout=120) as client:
        # Chat
        reserve = chat_prepared.input_bound * KIMI_IN // 1_000_000 + 2568 * KIMI_OUT // 1_000_000
        if used + reserve > CAP:
            raise Rejected("batch_budget")
        body = {"model": "kimi-k3.1-pro", "messages": list(chat_prepared.messages), "max_tokens": 2568,
                "reasoning_effort": "low", "stream": False, "response_format": {"type": "json_object"}}
        data = await post(client, KIMI_URL, kimi_key, body)
        used += cost(data["usage"], (KIMI_IN, KIMI_OUT, KIMI_CACHE))
        article = parse_article(data["choices"][0]["message"]["content"], chat_prepared)
        results.append({"mode": "chat", "article": article.model_dump(mode="json"),
                        "input": data["usage"]["prompt_tokens"], "output": data["usage"]["completion_tokens"]})
        save()
        print(json.dumps({"stage": "chat", "used": used}, ensure_ascii=False))
        # Memory
        reserve = memory_prepared.input_bound * KIMI_IN // 1_000_000 + 2568 * KIMI_OUT // 1_000_000
        if used + reserve > CAP:
            raise Rejected("batch_budget")
        body["messages"] = list(memory_prepared.messages)
        data = await post(client, KIMI_URL, kimi_key, body)
        used += cost(data["usage"], (KIMI_IN, KIMI_OUT, KIMI_CACHE))
        article = parse_article(data["choices"][0]["message"]["content"], memory_prepared)
        results.append({"mode": "memory", "article": article.model_dump(mode="json"),
                        "input": data["usage"]["prompt_tokens"], "output": data["usage"]["completion_tokens"]})
        save()
        print(json.dumps({"stage": "memory", "used": used}, ensure_ascii=False))
        # Literary extraction
        exchanges = [{"id": f"chat-{i}", "speaker": item.role, "text": item.text} for i, item in enumerate(build_chat(case))]
        packet = {"character": case_file["persona"], "day": "2026-12-07", "cutoff": 1796572800, "exchanges": exchanges}
        messages = [{"role": "system", "content": EXTRACT_PROMPT},
                    {"role": "user", "content": json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(",", ":"))}]
        bound = model_input_bound(messages, {})
        reserve = bound * DS_IN // 1_000_000 + 1200 * DS_OUT // 1_000_000
        if used + reserve > CAP:
            raise Rejected("batch_budget")
        ds_body = {"model": "deepseek-flash", "messages": messages, "max_tokens": 1200, "stream": False,
                   "response_format": {"type": "json_object"}, "thinking": {"type": "disabled"}}
        data = await post(client, DS_URL, ds_key, ds_body)
        used += cost(data["usage"], (DS_IN, DS_OUT, 0))
        raw = data["choices"][0]["message"]["content"]
        raw_sources = {f"chat-{i}": item["text"] for i, item in enumerate(exchanges)}
        material = validate_literary(raw, SimpleNamespace(raw=raw_sources), None)
        mode, lit_packet, evidence_ids = material.author_packet(len(exchanges), 1796572800)
        lit_prepared = prepare(fixture((), roles, target), "D", skill_version=WRITING_VERSION, narration="third",
                               evidence=(mode, lit_packet, evidence_ids))
        # Literary author
        reserve = lit_prepared.input_bound * KIMI_IN // 1_000_000 + 2568 * KIMI_OUT // 1_000_000
        if used + reserve > CAP:
            raise Rejected("batch_budget")
        body["messages"] = list(lit_prepared.messages)
        data = await post(client, KIMI_URL, kimi_key, body)
        used += cost(data["usage"], (KIMI_IN, KIMI_OUT, KIMI_CACHE))
        article = parse_article(data["choices"][0]["message"]["content"], lit_prepared)
        results.append({"mode": "literary", "article": article.model_dump(mode="json"),
                        "input": data["usage"]["prompt_tokens"], "output": data["usage"]["completion_tokens"]})
        save()
        print(json.dumps({"stage": "literary", "used": used}, ensure_ascii=False))
        (out / "literary-material.json").write_text(json.dumps(material.model_dump(mode="json"), ensure_ascii=False, indent=2))
    order = list(results)
    random.SystemRandom().shuffle(order)
    mapping = {f"匿名 {chr(65+i)}": item["mode"] for i, item in enumerate(order)}
    anonymous = ["# W8 三模式匿名作品", ""]
    total = 0
    for i, item in enumerate(order):
        anonymous += [f"## 匿名 {chr(65+i)}", "", f"### {item['article']['title']}", "", item["article"]["body"], ""]
        total += item["input"] * KIMI_IN // 1_000_000 + item["output"] * KIMI_OUT // 1_000_000
    (out / "anonymous.md").write_text("\n".join(anonymous))
    (out / "private-mapping.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=2))
    (out / "results.json").write_text(json.dumps({"actual_micro_cny": used, "results": results}, ensure_ascii=False, indent=2))
    for name in ("anonymous.md", "private-mapping.json", "results.json"):
        os.chmod(out / name, 0o600)
    print(json.dumps({"done": len(results), "actual_micro_cny": used, "output": str(out)}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (Rejected, OSError, ValueError, KeyError, TypeError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from error
