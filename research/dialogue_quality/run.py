"""Capture the native baseline with offline, synthetic model replies."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from bigfatfish.bot import Bot
from bigfatfish.model import DeepSeek
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.persona.style import bubbles
from bigfatfish.settings import Settings
from bigfatfish.store import Store

from .cards import CARD_FILES, export
from .cases import Case, load_cases

STUB = "D11 固定传输标记。"
VAULT_MARKER = "仅用于隔离测试的虚构命题紫色方舟"


class Recorder(PromptBuilder):
    estimates = {}

    def assemble(self, *args, **kwargs):
        result = super().assemble(*args, **kwargs)
        self.estimates = result.module_estimates()
        return result


async def run(cases: list[Case], *, director: bool = True) -> list[dict]:
    records = []
    requests = []

    def respond(request: httpx.Request):
        assert request.url.host == "d11.invalid" and request.url.path == "/chat/completions"
        body = json.loads(request.content)
        assert VAULT_MARKER not in request.content.decode()
        assert not body.get("tools")
        raw = (
            json.dumps({"reply": STUB}, ensure_ascii=False) if body.get("response_format") else STUB
        )
        requests.append({"wire": body, "raw_reply": raw})
        return httpx.Response(
            200,
            json={
                "id": "d11-offline",
                "model": "deepseek-flash",
                "choices": [{"message": {"role": "assistant", "content": raw}}],
            },
        )

    with TemporaryDirectory(prefix="bff-d11-baseline-") as work:
        path = Path(work)
        roles, vaults = path / "roles", path / "synthetic-vaults"
        roles.mkdir()
        vaults.mkdir(mode=0o700)
        for source in CARD_FILES.values():
            (roles / source.name).write_bytes(source.read_bytes())
        vault = vaults / CARD_FILES["vera"].name
        vault.write_text(
            json.dumps(
                {
                    "persona": "shen_jianwei",
                    "clues": {"test-cue": {"text": "D11 合成线索：月面稻田"}},
                    "secrets": {
                        "test-secret": {"fact": VAULT_MARKER, "requires": ["test-cue"]},
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        vault.chmod(0o600)
        settings = Settings(
            _env_file=None,
            data_dir=path,
            persona_dir=roles,
            plot_dir=vaults,
            agent_tools_enabled=False,
            agent_web_enabled=False,
            experimental_director=director,
            max_output_tokens=900,
        )
        async with (
            Store.open(":memory:") as store,
            httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as http,
        ):
            bot = Bot(
                settings,
                store,
                DeepSeek("offline-stub", "https://d11.invalid", "deepseek-flash", 5, http=http),
            )
            recorder = Recorder(settings.context_chars)
            bot.prompt_builder = recorder
            for case in cases:
                scope = case.id
                role = CARD_FILES[case.role].stem if case.role in CARD_FILES else "default"
                await store.register(scope)
                await store.set_state(scope, "allowed")
                await store.consent(scope)
                await store.grant_persona(scope, role, True)
                await store.select_persona(scope, role)
                persona, _ = await bot.personas.resolve(scope)
                assert persona.id == role
                for index, (question, answer) in enumerate(case.history):
                    assert await store.record_chat(
                        scope,
                        role,
                        persona.version,
                        question,
                        answer,
                        ("fixture", 0, 0),
                        origin=f"fixture:{scope}:{index}",
                    )
                before = len(requests)
                observed = {}

                async def deliver(text, observed=observed, style=persona.reply_style):
                    observed["preview"] = text
                    observed["bubbles"] = bubbles(text, style, 1700, 8)
                    return text

                start = perf_counter()
                reply = await bot.chat(scope, case.user, origin=f"test:{scope}", deliver=deliver)
                elapsed = round((perf_counter() - start) * 1000, 3)
                assert reply == STUB
                records.append(
                    {
                        "id": scope,
                        "persona": role,
                        "version": persona.version,
                        "requests": requests[before:],
                        "layer_estimates": recorder.estimates,
                        "processed": observed,
                        "stored_reply": (await store.history(scope, 1, persona_id=role))[-1][-1],
                        "offline_ms": elapsed,
                    }
                )
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    capture = sub.add_parser("capture")
    capture.add_argument(
        "--set", choices=("screening", "formal", "holdout", "persona"), default="screening"
    )
    capture.add_argument("--director-off", action="store_true")
    capture.add_argument("--output", type=Path, required=True)
    cards = sub.add_parser("cards")
    cards.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "cards":
        export(args.output_dir)
    else:
        results = asyncio.run(run(load_cases(args.set), director=not args.director_off))
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(
                {"mode": "offline_stub", "records": results}, output, ensure_ascii=False, indent=2
            )


if __name__ == "__main__":
    main()
