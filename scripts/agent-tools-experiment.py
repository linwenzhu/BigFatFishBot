"""Run two public, synthetic prompts per variant in a new in-memory database."""

import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter

import httpx

from bigfatfish.bot import Bot
from bigfatfish.files import atomic_write, private_dir
from bigfatfish.model import DeepSeek
from bigfatfish.persona.config import Persona
from bigfatfish.settings import Settings
from bigfatfish.store import Store

REALITY = (
    "DeepSeek Web Tools 最新文档：内置联网与 JSON Output 能否在同一条 Chat Completions 请求中使用？"
)
CANON = "APHELION 是什么？像微信私聊一样用你自己的话说两句，说说你在里面做什么。"
VERA_PROJECTION = Persona(
    id="vera_public_fixture",
    name="沈见微公开测试投影",
    core="我是沈见微，APHELION 的队长。一支偶像团队是大家一起扛下来的工作，我负责协调团队和舞台准备。",
    voice="清醒、克制，像微信私聊一样自然。可以说自己的想法。两句话以内。",
    story_tracks={"stage": "团队正在讨论舞台排练"},
)


class Measure:
    def __init__(self, backend):
        self.backend = backend
        self.name = backend.name
        self.rows = []

    async def complete(self, messages, **options):
        start = perf_counter()
        result = await self.backend.complete(messages, **options)
        tools = options.get("tools") or []
        self.rows.append(
            {
                "ms": round((perf_counter() - start) * 1000),
                "input": result.prompt_tokens,
                "output": result.completion_tokens,
                "tool": tools[0].get("type") if tools else None,
                "json": bool(options.get("json_mode")),
            }
        )
        return result


async def run(args):
    settings = Settings(
        _env_file=args.env,
        data_dir=args.output.parent,
        persona_dir=None,
        plot_dir=None,
        experimental_director=True,
        agent_tools_enabled=args.variant != "A",
        agent_web_enabled=args.variant != "A",
        agent_model_loops=0,
    )
    if settings.deepseek_api_key is None or settings.deepseek_base_url.host != "api.deepseek.com":
        raise ValueError("需要官方 DeepSeek API 配置")
    cases = []
    async with httpx.AsyncClient(trust_env=False) as client, Store.open(":memory:") as store:
        backend = Measure(
            DeepSeek(
                settings.deepseek_api_key.get_secret_value(),
                str(settings.deepseek_base_url),
                settings.deepseek_model,
                settings.deepseek_timeout,
                http=client,
            )
        )
        bot = Bot(settings, store, backend)
        if args.variant == "B":
            record_chat = store.record_chat

            async def record_without_archive_guard(*values, **keywords):
                # Negative control. This experiment uses only a private in-memory database.
                keywords["external"] = False
                return await record_chat(*values, **keywords)

            store.record_chat = record_without_archive_guard
        for user, persona_id, question in (
            ("synthetic_reality", "default", REALITY),
            ("synthetic_canon", VERA_PROJECTION.id, CANON),
        ):
            await store.register(user)
            await store.set_state(user, "allowed")
            await store.consent(user)
            await store.grant_persona(user, persona_id, True)
            role = (
                VERA_PROJECTION
                if persona_id == VERA_PROJECTION.id
                else bot.personas.registry.get(persona_id)
            )
            if role is None:
                raise ValueError(f"未加载实验人格 {persona_id}")
            count = len(backend.rows)
            start = perf_counter()
            reply = await bot.chat(user, question, persona=role, origin=user)
            cases.append(
                {
                    "persona": persona_id,
                    "reply": reply,
                    "requests": backend.rows[count:],
                    "elapsed_ms": round((perf_counter() - start) * 1000),
                    "saved_turns": len(await store.history(user, 10, persona_id=persona_id)),
                }
            )
    if args.variant != "A":
        from bigfatfish.agent.web import read_page

        started = perf_counter()
        page = await read_page("https://api-docs.deepseek.com/guides/web_tools/")
        page_outcome = {
            "ms": round((perf_counter() - started) * 1000),
            "error": page.error,
            "length": len(page.content),
            "sources": [s.url for s in page.sources],
        }
    else:
        page_outcome = None
    private_dir(args.output.parent)
    atomic_write(
        args.output,
        json.dumps(
            {"variant": args.variant, "cases": cases, "page": page_outcome},
            indent=2,
            ensure_ascii=False,
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("variant", choices="ABC")
    for name in ("env", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    asyncio.run(run(parser.parse_args()))
