"""Compare three VERA prompt configurations using synthetic conversations only."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from bigfatfish.bot import Bot
from bigfatfish.model import Completion, DeepSeek, EmptyCompletion, ModelUnavailable
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.settings import Settings
from bigfatfish.store import Store

ROOT = Path(__file__).resolve().parents[1]
ROLES = ROOT / "characters/vera"
ROLE = "shen_jianwei"
HOLDOUT = {
    "detour": ("诶", "先不说团里的事。你能不能说点我没想到的？", "这个我没兴趣，你还有别的主意吗"),
    "misread": (
        "行吧，你这位大人物当然顾不上我。",
        "你刚刚那句让我像在无理取闹。",
        "别解释了，换个话题。",
    ),
    "work_to_private": (
        "老师给我的两版和声听起来一样，你能帮我听听吗？",
        "算了，收工了。你知道我昨晚和谁吃饭吗？",
    ),
}


class Recorder:
    name = "synthetic-offline"

    def __init__(self, backend: DeepSeek | None):
        self.backend = backend
        self.calls: list[dict] = []
        if backend:
            self.name = backend.name

    async def complete(self, messages, **options):
        start = perf_counter()
        wire = {
            "messages": messages,
            "options": options,
            "rough_input_tokens": sum(len(m["content"].encode()) // 2 + 12 for m in messages),
        }
        self.calls.append(wire)
        if not self.backend:
            reply = "合成占位回复，仅用于检查提示词。"
            if options.get("json_mode"):
                reply = json.dumps({"reply": reply, "story": None, "intention": None})
            return Completion(reply, wire["rough_input_tokens"], 20)
        try:
            result = await self.backend.complete(messages, **options)
        except EmptyCompletion as error:
            wire["usage"] = [error.prompt_tokens, error.completion_tokens]
            wire["status"] = "empty"
            raise
        except ModelUnavailable:
            wire["status"] = "unavailable"
            raise
        else:
            wire["usage"] = [result.prompt_tokens, result.completion_tokens]
            wire["status"] = "ok"
            return result
        finally:
            wire["elapsed_ms"] = round((perf_counter() - start) * 1000)


class TracedBuilder(PromptBuilder):
    def __init__(self, context_chars):
        super().__init__(context_chars)
        self.last_prompt = None

    def assemble(self, *args, **kwargs):
        prompt = super().assemble(*args, **kwargs)
        self.last_prompt = prompt
        return prompt


async def run(env: Path | None):
    base = dict(
        context_chars=18000,
        max_input_chars=6000,
        max_output_tokens=1050,
        experimental_director=True,
        agent_tools_enabled=False,
        agent_web_enabled=False,
        global_daily_requests=24,
        user_daily_requests=8,
        user_daily_tokens=180000,
        global_daily_cost_micros=100000,
        input_price_micros_per_million=300000,
        output_price_micros_per_million=1200000,
        global_daily_tokens=600000,
    )
    credentials = Settings(_env_file=env) if env else None
    if credentials and (
        not credentials.deepseek_api_key
        or str(credentials.deepseek_base_url) != "https://api.deepseek.com/"
        or credentials.deepseek_model != "deepseek-flash"
    ):
        raise ValueError("真实对照须使用官方 DeepSeek Flash 凭证")
    settings = Settings(_env_file=None, **base)
    control = json.loads((ROLES / f"versions/v5/{ROLE}.json").read_bytes())
    treatment = json.loads((ROLES / f"{ROLE}.json").read_bytes())
    layout_only = treatment | {
        "roleplay": treatment["roleplay"]
        | {
            "reminder": "",
            "fixed_examples": [],
            "dynamic_examples": [],
        }
    }
    assert control["model"] == layout_only["model"] == treatment["model"]
    rows = {}
    async with httpx.AsyncClient(trust_env=False) as http, Store.open(":memory:") as store:
        model = Recorder(
            DeepSeek(
                credentials.deepseek_api_key.get_secret_value(),
                str(credentials.deepseek_base_url),
                credentials.deepseek_model,
                22,
                http=http,
            )
            if credentials
            else None
        )
        with TemporaryDirectory(prefix="vera-v6-synthetic-") as directory:
            directory = Path(directory)
            public, private = directory / "personas", directory / "synthetic-plot"
            public.mkdir()
            private.mkdir(mode=0o700)
            vault = private / f"{ROLE}.json"
            vault.write_text(
                json.dumps(
                    {
                        "persona": ROLE,
                        "clues": {"test-cue": {"text": "测试用的灰色航行卡片"}},
                        "secrets": {
                            "test-secret": {
                                "fact": "合成测试里的有限视角命题紫石四号",
                                "requires": ["test-cue"],
                            }
                        },
                    },
                    ensure_ascii=False,
                )
            )
            vault.chmod(0o600)
            settings = settings.model_copy(update={"persona_dir": public, "plot_dir": private})
            bots = {}
            for group, card in (("a-v5", control), ("b-layout", layout_only), ("c-v6", treatment)):
                (public / f"{ROLE}.json").write_text(json.dumps(card, ensure_ascii=False))
                bot = Bot(settings, store, model)
                bot.prompt_builder = TracedBuilder(settings.context_chars)
                bots[group] = bot
                rows[group] = {label: [] for label in HOLDOUT}
            for label, dialogue in HOLDOUT.items():
                for group in bots:
                    scope = f"{group}-{label}"
                    await store.register(scope)
                    await store.set_state(scope, "allowed")
                    await store.consent(scope)
                    await store.grant_persona(scope, ROLE, True)
                    await store.select_persona(scope, ROLE)
                for number, text in enumerate(dialogue, start=1):
                    for group, bot in bots.items():
                        scope = f"{group}-{label}"
                        bot.prompt_builder.last_prompt = None
                        before = len(model.calls)
                        reply = await bot.chat(scope, text, origin=f"{scope}-{number}")
                        calls = model.calls[before:]
                        prompt = bot.prompt_builder.last_prompt
                        rows[group][label].append(
                            {
                                "user": text,
                                "reply": reply,
                                "requests": calls,
                                "final_layers": prompt.module_estimates() if prompt else {},
                            }
                        )
        usage = await store._rows("SELECT SUM(cost) FROM model_daily WHERE scope = 'global'")
    return {
        "mode": "live" if env else "offline",
        "requests": len(model.calls),
        "cost_micros": usage[0][0],
        "groups": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--approved-live-env", type=Path, help="Only after approving the experiment budget"
    )
    args = parser.parse_args()
    with open(args.output, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
        json.dump(asyncio.run(run(args.approved_live_env)), output, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
