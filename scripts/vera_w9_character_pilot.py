#!/usr/bin/env python3
"""W9 A/B/C Kimi character-fiction pilot. Preflight by default; paid mode needs explicit approval."""

import asyncio
import hashlib
import json
import os
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import httpx

from bigfatfish.daily_writing.context import prepare
from bigfatfish.daily_writing.contracts import Material, Rejected, WritingInput
from bigfatfish.daily_writing.literary import LiteraryMaterial
from bigfatfish.daily_writing.skill import CHARACTER_VERSION, WRITING_VERSION
from bigfatfish.daily_writing.writer import parse_article

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "research/dialogue_quality/w8/cases.json"
MATERIAL = ROOT / "research/dialogue_quality/w8/live-2026-12-07/literary-material.json"
MATERIAL_SHA = "ca8744615a9c3cc77b52fa157a19ce0101156f4e67420d043457c83fa2689318"
KIMI_URL = "https://api.moonshot.cn/v1/chat/completions"
CAP = 1_200_000
IN_RATE, OUT_RATE, CACHE_RATE = 13_000_000, 68_000_000, 1_300_000
SYN, PERSONA, VERSION, ZONE = "syn-w9", "shen_jianwei", 13, "Asia/Shanghai"
TARGET = date(2026, 12, 7)
CUTOFF = 1796572800


def micros(prompt, output, cached=0):
    return (prompt * IN_RATE + output * OUT_RATE - cached * CACHE_RATE) // 1_000_000


def role_material(text):
    start = datetime.combine(TARGET, time.min, timezone(timedelta(hours=8)))
    return Material(channel="qq", synthetic_user_id=SYN, persona_id=PERSONA, persona_version=VERSION,
                    source_id="role", observed_at=start, knowledge="known", visibility="vera", text=text)


def base_fixture(role):
    return WritingInput(channel="qq", synthetic_user_id=SYN, persona_id=PERSONA, persona_version=VERSION,
                        case_id="syn-w9", target_date=TARGET, timezone=ZONE, messages=(),
                        character_visible_profile=role)


def load_material():
    raw = MATERIAL.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MATERIAL_SHA:
        raise Rejected("material_hash_mismatch")
    material = LiteraryMaterial.model_validate_json(raw)
    return raw, material


def make_arms(role, material):
    packet = material.author_packet(12, CUTOFF)
    fixture = base_fixture(role)
    arms = []
    for code, version in (("A", None), ("B", WRITING_VERSION), ("C", CHARACTER_VERSION)):
        prepared = prepare(fixture, "D", skill_version=version, narration="third", evidence=packet)
        if prepared.skip:
            raise Rejected(f"{code}:{prepared.skip}")
        arms.append((code, version, prepared))
    return arms


def preflight(arms, material_raw):
    rows = []
    total = 0
    for code, version, prepared in arms:
        reserve = (prepared.input_bound * IN_RATE + 2568 * OUT_RATE) // 1_000_000
        total += reserve
        rows.append({"arm": code, "skill": version or "none", "input_bound": prepared.input_bound,
                     "prompt_hash": prepared.prompt_hash, "reserved_micros": reserve,
                     "system_hash": hashlib.sha256(prepared.messages[0]["content"].encode()).hexdigest()})
    return {"material_sha256": hashlib.sha256(material_raw).hexdigest(), "arms": rows,
            "total_reserved_micros": total, "budget_cap_micros": CAP,
            "within_budget": total <= CAP}


def key():
    env = {}
    for line in (Path.home() / "Library/Application Support/BigFatFishBot-D14/3614b03/state/core.env").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            env[k] = v.strip().strip('"')
    return env["KIMI_API_KEY"]


async def post(client, key_value, prepared):
    body = {"model": "kimi-k3.1-pro", "messages": list(prepared.messages), "max_tokens": 2568,
            "reasoning_effort": "low", "stream": False, "response_format": {"type": "json_object"}}
    submitted = False

    async def restrict(request):
        nonlocal submitted
        if submitted or request.method != "POST" or str(request.url) != KIMI_URL:
            raise Rejected("egress_blocked")
        if json.loads(request.content) != body:
            raise Rejected("egress_payload_changed")
        submitted = True

    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=0), follow_redirects=False,
                                 trust_env=False, timeout=120, event_hooks={"request": [restrict]}) as http:
        response = await http.post(KIMI_URL, headers={"Authorization": f"Bearer {key_value}"}, json=body)
    if response.status_code != 200:
        raise Rejected(f"http_{response.status_code}")
    data = response.json()
    if data.get("model") != "kimi-k3.1-pro":
        raise Rejected("unexpected_model_identity")
    choice = data["choices"][0]
    if choice.get("finish_reason") != "stop":
        raise Rejected("truncated_or_incomplete")
    usage = data.get("usage") or {}
    prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not isinstance(prompt, int) or not isinstance(output, int) or prompt <= 0 or output <= 0:
        raise Rejected("missing_usage")
    cached = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    return choice["message"]["content"], prompt, output, cached, data.get("model"), choice.get("finish_reason")


def persist(path, attempts):
    path.write_text(json.dumps(attempts, ensure_ascii=False, indent=2))
    os.chmod(path, 0o600)


async def live(arms, out):
    if not (os.environ.get("W9_APPROVED") == "yes"):
        raise Rejected("w9_budget_not_approved")
    pf = preflight(arms, load_material()[0])
    if not pf["within_budget"]:
        raise Rejected("budget")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    attempts = []
    used = 0
    key_value = key()
    async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=0), follow_redirects=False,
                                 trust_env=False, timeout=120) as client:
        for code, version, prepared in arms:
            reserve = (prepared.input_bound * IN_RATE + 2568 * OUT_RATE) // 1_000_000
            if used + reserve > CAP:
                raise Rejected("batch_budget")
            attempt = {"arm": code, "skill": version or "none", "attempt": str(__import__("uuid").uuid4()),
                       "reserved_micros": reserve, "status": "reserved", "input_bound": prepared.input_bound}
            attempts.append(attempt)
            persist(out / "attempts.json", attempts)
            content, prompt, output, cached, model, finish = await post(client, key_value, prepared)
            actual = micros(prompt, output, cached)
            attempt.update({"status": "settled", "prompt_tokens": prompt, "completion_tokens": output,
                            "cached_tokens": cached, "model": model, "finish_reason": finish,
                            "actual_micros": actual})
            used += actual
            persist(out / "attempts.json", attempts)
            article = parse_article(content, prepared)
            (out / f"{code}.json").write_text(json.dumps({"article": article.model_dump(mode="json"), "attempt": attempt}, ensure_ascii=False, indent=2))
            os.chmod(out / f"{code}.json", 0o600)
    order = list(arms)
    random.SystemRandom().shuffle(order)
    mapping = {}
    anonymous = ["# W9 CP 同人匿名读本", ""]
    for index, (code, version, _prepared) in enumerate(order):
        item = json.loads((out / f"{code}.json").read_text())
        label = chr(65 + index)
        mapping[f"匿名 {label}"] = {"arm": code, "skill": version or "none"}
        anonymous += [f"## 匿名 {label}", "", f"### {item['article']['title']}", "", item["article"]["body"], ""]
    (out / "anonymous.md").write_text("\n".join(anonymous))
    (out / "private-mapping.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=2))
    for name in ("anonymous.md", "private-mapping.json"):
        os.chmod(out / name, 0o600)
    print(json.dumps({"done": len(arms), "actual_micros": used, "output": str(out)}, ensure_ascii=False))


def main():
    raw, material = load_material()
    case_file = json.loads(CASES.read_text())
    role = role_material(case_file["persona"])
    arms = make_arms(role, material)
    pf = preflight(arms, raw)
    print(json.dumps(pf, ensure_ascii=False, indent=2))
    if "--live" not in sys.argv:
        return
    asyncio.run(live(arms, Path(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else Path("/tmp/w9-live")))


if __name__ == "__main__":
    try:
        main()
    except (Rejected, OSError, ValueError, KeyError, TypeError, IndexError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2) from None
