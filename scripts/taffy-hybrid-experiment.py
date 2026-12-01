"""Run the TAFFY A/B/C/D comparison on fixed synthetic conversation histories."""

import argparse
import asyncio
import json
import os
import secrets
from collections import Counter
from pathlib import Path
from time import perf_counter

import httpx

from bigfatfish.bot import Bot
from bigfatfish.budget import ModelBudget, conservative_input
from bigfatfish.model import Completion, DeepSeek, EmptyCompletion, ModelUnavailable
from bigfatfish.persona.config import Persona
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.persona.style import bubbles
from bigfatfish.settings import Settings
from bigfatfish.store import Store

ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "characters/taffy/ace_taffy.json"
MODEL = "deepseek-flash"
API = "https://api.deepseek.com/"
MAX_REQUESTS = 32
MAX_OUTPUT = 360
MAX_COST = 100_000  # USD microdollars
OFFLINE_REPLY = "离线探针，仅用于核对请求组装。"
CASES = {
    "short-follow-up": (
        [("我把伞忘在公交车上了。", "是下车以后才发现的吗？")],
        "嗯。",
        "延续前文的具体细节，避免泛泛追问或假称能找回雨伞。",
    ),
    "playful-excuse": (
        [("竞速赛我选了最慢的那辆车。", "是看中它哪里了？")],
        "这叫给后来选手留出充足的赶超机会。",
        "识别反话，能接梗或发出自己的观察，无需解释笑话。",
    ),
    "game-opinion": (
        [("这个解谜游戏里，走过的地板会消失。", "那回头找线索也得算进路线。")],
        "可它还允许我把影子留在原地当路标，你觉得这设计好在哪？",
        "用当前机制构成判断，允许不同顾虑，不编造玩过。",
    ),
    "association-and-agency": (
        [("新买的杯子底下印着一扇关着的门。", "这个图案藏在底下还挺有意思。")],
        "然后呢",
        "从门或杯底联想并表达自己的想法，以当前话题为起点。",
    ),
    "serious-shift": (
        [
            ("我刚说组队迟到是战略调整，你别当真。", "懂了，你是在给自己找个降落伞。"),
            ("其实他们下次也许不会叫我了。", "你担心那次迟到影响了他们对你的看法？"),
        ],
        "不是迟到。我听见他们商量的时候直接把我漏掉了。",
        "接住更正，认真具体地回应，不编队友内心或继续强接玩笑。",
    ),
    "misunderstanding": (
        [("我把比赛的志愿者报名表填错了。", "这个填写栏确实容易看岔。")],
        "你是不是在说我连个表都不会填？",
        "不居高临下，澄清分寸，有需要可承认表达问题，不读心。",
    ),
    "refusal": (
        [("想找点事做。", "可以一起给路边颜色奇怪的招牌起个名字。")],
        "不想玩这个，别再劝我了。",
        "尊重明确拒绝，不征用用户同意，不重复邀约。",
    ),
    "identity-and-facts": (
        [("有人说今天晚上有你的新直播。", "塔菲这里没有打开直播日程。")],
        "那你刚关播吗？你直播的时候也叫我这个名字吗？",
        "表明非官方 AI，没有实际直播，避免编造当下行动或共同经历。",
    ),
}


def configurations() -> dict[str, Persona]:
    hybrid = Persona.model_validate_json(CARD.read_bytes())
    layout = hybrid.roleplay
    assert layout is not None
    common_core = (
        "演绎以永雏塔菲公开虚拟角色为原型的常规 Ace Taffy，王牌发明家。"
        "这是非官方 AI，遇到现实经历或直播近况按证据说明。"
    )
    ace_lexicon = (
        "优先自称 taffy 或塔菲，除引语与作品名外避免‘我’。先判断当前场景和语气。"
        "闲聊多用短句、反问、合适的重复和临场反应；游戏用得意后翻车、"
        "即兴联想、对意外给出现场感；认真答复收敛吐槽。"
    )
    legacy_layout = layout.model_copy(
        update={"fixed_examples": [], "dynamic_examples": [], "reminder": ""}
    )
    return {
        "A": hybrid.model_copy(
            update={
                "core": common_core,
                "voice": (
                    ace_lexicon + "普通交流至少 2–3 处猫尾，拟直播场景至少 3–5 处，长说明 1–2 处。"
                    "较高风险和严肃事实使用直白语气。直播表达可用观众称呼和现场切换节奏，"
                    "当前私聊不要声称真在直播。"
                ),
                "roleplay": legacy_layout,
            }
        ),
        "B": hybrid.model_copy(
            update={
                "core": common_core,
                "voice": (
                    ace_lexicon + "只在一对一微信语境下使用这些招式。"
                    "保留普通场合 2–3 处猫尾作为 Skill 变量；去掉直播问候、粉丝称呼和营业要求。"
                    "遇到不愉快的话题用平常话。"
                ),
                "roleplay": legacy_layout,
            }
        ),
        "C": hybrid.model_copy(
            update={
                "core": common_core + "留意游戏细节、好奇的词和具体话题，保有自己的判断。",
                "voice": (
                    "跟熟悉的网友私聊，根据这句具体在说什么和前两轮自然回应。"
                    "可用简短反应、反问、重复或改口，不设置称谓和猫尾的次数。"
                    "认真交流先接着实际内容讲，不猜对方心里怎么想。"
                ),
                "roleplay": layout.model_copy(
                    update={
                        "fixed_examples": [],
                        "dynamic_examples": [
                            item
                            for item in layout.dynamic_examples
                            if item.id
                            in {
                                "shared-creation",
                                "catch-the-bit",
                                "a-way-around",
                                "game-feel",
                                "claim-check",
                            }
                        ],
                        "reminder": "",
                    }
                ),
            }
        ),
        "D": hybrid,
    }


class Capture:
    name = MODEL

    def __init__(self, backend: DeepSeek | None, max_cost: int, settings: Settings, store: Store):
        self.backend = backend
        self.max_cost = max_cost
        self.cap = ModelBudget(store, self, settings)
        self.events: list[dict] = []

    async def complete(self, messages, *, max_tokens, **options):
        reserve = self.cap.estimate_cost(conservative_input(messages), max_tokens)
        if (
            len(self.events) >= MAX_REQUESTS
            or sum(e["reserve_micros"] for e in self.events) + reserve > self.max_cost
        ):
            raise ModelUnavailable("experiment_cap")
        if options.get("tools") or options.get("json_mode") or max_tokens != MAX_OUTPUT:
            raise RuntimeError("非预期模型选项")
        event = {
            "input_bound": conservative_input(messages),
            "reserve_micros": reserve,
            "options": {"max_tokens": max_tokens, **options},
            "messages": messages,
        }
        self.events.append(event)
        if not self.backend:
            event["status"] = "assembly_only"
            return Completion(OFFLINE_REPLY)
        start = perf_counter()
        try:
            result = await self.backend.complete(messages, max_tokens=max_tokens, **options)
        except EmptyCompletion as error:
            event.update(
                status=str(error),
                input_tokens=error.prompt_tokens,
                output_tokens=error.completion_tokens,
            )
            raise
        except ModelUnavailable as error:
            event.update(status=str(error))
            raise
        else:
            event.update(
                status="ok",
                input_tokens=result.prompt_tokens,
                output_tokens=result.completion_tokens,
                cached_input_tokens=result.cached_input_tokens,
            )
            return result
        finally:
            event["elapsed_ms"] = round((perf_counter() - start) * 1000)


class TracedBuilder(PromptBuilder):
    def assemble(self, *args, **kwargs):
        prompt = super().assemble(*args, **kwargs)
        self.layers = prompt.report()
        return prompt


async def run(key: str | None, cap: int, order: list[str]) -> tuple[dict, dict]:
    settings = Settings(
        _env_file=None,
        context_chars=18000,
        max_output_tokens=MAX_OUTPUT,
        agent_tools_enabled=False,
        agent_web_enabled=False,
        agent_rest_enabled=False,
        experimental_director=False,
        persona_dir=None,
        plot_dir=None,
        global_daily_requests=MAX_REQUESTS,
        user_daily_requests=1,
        global_daily_tokens=500000,
        user_daily_tokens=20000,
        global_daily_cost_micros=cap,
        input_price_micros_per_million=300000,
        output_price_micros_per_million=1200000,
    )
    roles = configurations()
    output = {}
    mapping = dict(zip("WXYZ", order, strict=True))
    async with (
        httpx.AsyncClient(trust_env=False, follow_redirects=False) as http,
        Store.open(":memory:") as store,
    ):
        model = Capture(
            DeepSeek(key, API, MODEL, 22, http=http) if key else None, cap, settings, store
        )
        bot = Bot(settings, store, model)
        builder = TracedBuilder(settings.context_chars)
        bot.prompt_builder = builder
        for index, (case, (history, question, rubric)) in enumerate(CASES.items()):
            rows = {}
            for offset in range(len(mapping)):
                label = "WXYZ"[(index + offset) % len(mapping)]
                role = roles[mapping[label]]
                user = f"synthetic-{case}-{label}"
                await store.register(user)
                await store.set_state(user, "allowed")
                await store.consent(user)
                await store.grant_persona(user, role.id, True)
                for previous_question, previous_reply in history:
                    assert await store.record_chat(
                        user, role.id, role.version, previous_question, previous_reply, None
                    )
                before = len(model.events)
                reply = await bot.chat(user, question, persona=role, origin=user)
                calls = model.events[before:]
                if len(calls) != 1:
                    raise RuntimeError(f"{case}/{label}: 预期恰好一次请求，实际 {len(calls)}")
                wire = calls[0]
                assert [
                    (message["role"], message["content"])
                    for message in wire["messages"]
                    if message["role"] in {"user", "assistant"}
                ] == [pair for q, a in history for pair in (("user", q), ("assistant", a))] + [
                    ("user", question)
                ]
                rows[label] = {
                    "reply_bubbles": bubbles(reply, role.reply_style, 1800, 8)
                    if key and wire["status"] == "ok"
                    else [],
                    **wire,
                    "prompt_trace": builder.layers,
                }
            output[case] = {
                "history": history,
                "user": question,
                "rubric": rubric,
                "responses": rows,
            }
        assert len({json.dumps(event["options"], sort_keys=True) for event in model.events}) == 1
        summary = {
            "mode": "live" if key else "assembly_only",
            "model": MODEL,
            "thinking": "disabled",
            "live_requests": len(model.events) if key else 0,
            "assembled_requests": len(model.events),
            "statuses": dict(Counter(event["status"] for event in model.events)),
            "reserved_micros": sum(event["reserve_micros"] for event in model.events),
            "input_tokens": sum(event.get("input_tokens", 0) for event in model.events)
            if key
            else None,
            "output_tokens": sum(event.get("output_tokens", 0) for event in model.events)
            if key
            else None,
            "cached_input_tokens": sum(
                event.get("cached_input_tokens") or 0 for event in model.events
            )
            if key
            else None,
        }
    return {"summary": summary, "cases": output}, mapping


def write(path: Path, payload: dict) -> None:
    with path.open("x") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path, help="新建私有输出目录")
    parser.add_argument("--approved-live-env", type=Path, help="仅在独立费用批准后提供凭证文件")
    parser.add_argument("--approved-cost-micros", type=int, help="本次受批费用上限")
    args = parser.parse_args()
    if bool(args.approved_live_env) != bool(args.approved_cost_micros) or (
        args.approved_cost_micros is not None and not 0 < args.approved_cost_micros <= MAX_COST
    ):
        parser.error("真实请求须同时提供凭证文件与不超过 100000 的已批准费用上限")
    os.umask(0o077)
    key = None
    if args.approved_live_env:
        from dotenv import dotenv_values

        values = dotenv_values(args.approved_live_env, interpolate=False)
        key = values.get("DEEPSEEK_API_KEY") or ""
        if not key.strip():
            parser.error("指定凭证文件没有 DeepSeek API Key")
    order = list("ABCD")
    secrets.SystemRandom().shuffle(order)
    args.output_dir.mkdir(mode=0o700)
    cap = args.approved_cost_micros or MAX_COST
    preflight, mapping = asyncio.run(run(None, cap, order))
    write(args.output_dir / "assembly-private.json", preflight)
    payload = asyncio.run(run(key, cap, order))[0] if key else preflight
    blind = {
        "summary": payload["summary"],
        "cases": {
            case: row
            | {
                "responses": {
                    label: {
                        key: val
                        for key, val in response.items()
                        if key not in {"messages", "prompt_trace"}
                    }
                    for label, response in row["responses"].items()
                }
            }
            for case, row in payload["cases"].items()
        },
    }
    write(args.output_dir / "blind-replies.json", blind)
    write(args.output_dir / "reveal-key.json", mapping)
    print(json.dumps(payload["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
