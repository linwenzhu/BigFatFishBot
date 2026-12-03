"""Capture the native baseline with offline, synthetic model replies."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from bigfatfish.bot import Bot
from bigfatfish.conversation import EngineManager
from bigfatfish.model import DeepSeek
from bigfatfish.persona.prompt import PromptBuilder
from bigfatfish.persona.style import bubbles
from bigfatfish.quality import Delivered
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import SillyTavernEngine, SillyTavernRuntime
from bigfatfish.store import Store

from .cards import CARD_FILES, export
from .cases import Case, load_cases
from .experiment import PREFLIGHT_SENTINEL
from .relay import relay_access

STUB = "D11 固定传输标记。"
VAULT_MARKER = "仅用于隔离测试的虚构命题紫色方舟"


class Recorder(PromptBuilder):
    estimates = {}

    def assemble(self, *args, **kwargs):
        result = super().assemble(*args, **kwargs)
        self.estimates = result.module_estimates()
        return result


async def run(
    cases: list[Case],
    *,
    director: bool = True,
    relay: str | None = None,
    strategies: dict[str, str] | None = None,
    rolling: bool = False,
    fixed: bool = False,
    json_only: bool = False,
    sillytavern: SillyTavernRuntime | None = None,
    taffy_card: Path | None = None,
    skill_dynamic: bool = True,
) -> list[dict]:
    records = []
    requests = []
    relay_origin, relay_token = relay_access(relay) if relay else ("", "")
    if strategies:
        engine = "spark-hybrid" if director else "spark-hybrid-text"
    else:
        engine = (
            "legacy-json-only" if json_only else "legacy" if director else "legacy-director-off"
        )
    if sillytavern:
        engine = "sillytavern"
    scope = ""

    async def respond(request: httpx.Request):
        assert request.url.host == "d11.invalid" and request.url.path == "/chat/completions"
        body = json.loads(request.content)
        assert VAULT_MARKER not in request.content.decode()
        assert not body.get("tools")
        if strategies is not None:
            section = strategies[scope]
            if not section.strip():
                raise ValueError(f"Missing upstream strategy for {scope}")
            body["messages"].insert(-1, {"role": "system", "content": "本轮表达策略：\n" + section})
        if json_only:
            body["response_format"] = {"type": "json_object"}
            body["messages"].insert(
                -1, {"role": "system", "content": '仅输出 JSON 对象 {"reply":"角色回复正文"}。'}
            )
        if relay:
            response = await relay_client.post(
                f"{relay_origin}/{engine}/{scope + ('-fixed' if fixed else '')}/v1/chat/completions",
                headers={"Authorization": f"Bearer {relay_token}"},
                json=body,
            )
            payload = response.json()
            requests.append({"wire": body, "status": response.status_code, "response": payload})
            if json_only and response.is_success:
                packet = json.loads(response.content)
                message = packet["choices"][0]["message"]
                try:
                    content = json.loads(message["content"])["reply"]
                except (TypeError, ValueError, KeyError):
                    content = ""
                message["content"] = content if isinstance(content, str) else ""
                return httpx.Response(response.status_code, json=packet)
            return response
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
            supplied = (taffy_card if source.stem == "ace_taffy" else None) or source
            if source.stem == "ace_taffy" and taffy_card:
                persona_data = json.loads(supplied.read_bytes())
                persona_data["skill"]["dynamic"] = skill_dynamic
                (roles / source.name).write_text(json.dumps(persona_data, ensure_ascii=False))
            else:
                (roles / source.name).write_bytes(supplied.read_bytes())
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
            httpx.AsyncClient(trust_env=False, timeout=70) as relay_client,
            httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as http,
        ):
            bot = Bot(
                settings,
                store,
                DeepSeek("offline-stub", "https://d11.invalid", "deepseek-flash", 35, http=http),
                engines=EngineManager(
                    {path.stem: "sillytavern" for path in CARD_FILES.values()},
                    factories={
                        "sillytavern": lambda _role, _version: SillyTavernEngine(sillytavern)
                    },
                )
                if sillytavern
                else None,
            )
            recorder = Recorder(settings.context_chars)
            bot.prompt_builder = recorder
            previous_history = []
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
                for fact in case.memory:
                    await bot.memories.remember(scope, role, persona.version, fact, pinned=True)
                fixture_history = previous_history if rolling else case.history
                for index, (question, answer) in enumerate(fixture_history):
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

                async def deliver(text, authorized, observed=observed, style=persona.reply_style):
                    if not await authorized():
                        return Delivered()
                    observed["preview"] = text
                    observed["bubbles"] = bubbles(text, style, 1700, 8)
                    return Delivered((text,), "accepted")

                start = perf_counter()
                reply = await bot.chat(scope, case.user, origin=f"test:{scope}", deliver=deliver)
                elapsed = round((perf_counter() - start) * 1000, 3)
                if not relay:
                    assert reply == STUB
                replies = await store.history(scope, 1, persona_id=role)
                status = (
                    "offline_stub"
                    if not relay or PREFLIGHT_SENTINEL in reply
                    else "real_model"
                    if observed
                    else "failed"
                )
                if rolling and observed:
                    previous_history.append((case.user, reply))
                records.append(
                    {
                        "id": scope,
                        "case_id": scope,
                        "engine": engine,
                        "status": status,
                        "reply": reply,
                        "persona": role,
                        "version": persona.version,
                        "requests": requests[before:],
                        "layer_estimates": recorder.estimates,
                        "processed": observed,
                        "stored_reply": replies[-1][-1] if observed and replies else None,
                        "elapsed_ms": elapsed,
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
    capture.add_argument("--relay", help="Independent D11 experiment gateway")
    capture.add_argument("--spark-packets", type=Path, help="Native Humanized Delivery JSONL")
    capture.add_argument("--long", help="Long-conversation fixture group ID")
    capture.add_argument("--rolling", action="store_true")
    capture.add_argument("--case", action="append")
    capture.add_argument("--json-only", action="store_true")
    capture.add_argument("--sillytavern-url")
    capture.add_argument("--chromium", type=Path)
    capture.add_argument("--output", type=Path, required=True)
    cards = sub.add_parser("cards")
    cards.add_argument("--output-dir", type=Path, required=True)
    cards.add_argument("--vera-peer", choices=("lin_zhaowan",))
    args = parser.parse_args()
    if args.command == "cards":
        export(args.output_dir, vera_peer=args.vera_peer)
    else:
        if args.long:
            from .cases import long_cases

            cases = dict(long_cases(fixed=not args.rolling)).get(args.long)
            if not cases:
                parser.error("Unknown long-conversation fixture")
        else:
            cases = load_cases(args.set)
        if args.case:
            cases = [case for case in cases if case.id in args.case]
        if not cases:
            parser.error("Case selection is empty")
        if args.json_only and (not args.director_off or args.spark_packets or not args.relay):
            parser.error("JSON-only ablation requires a real relay and Director off")
        if args.relay and args.set not in {"screening", "holdout"}:
            parser.error("Select cases from a registered experiment matrix")
        strategies = None
        if args.spark_packets:
            packets = [
                json.loads(line)
                for line in args.spark_packets.read_text(encoding="utf-8").splitlines()
            ]
            strategies = {packet["id"]: packet["promptSection"] for packet in packets}

        async def selected_run():
            runtime = (
                SillyTavernRuntime(args.sillytavern_url, args.chromium)
                if args.sillytavern_url
                else None
            )
            try:
                return await run(
                    cases,
                    director=not args.director_off,
                    relay=args.relay,
                    strategies=strategies,
                    rolling=args.rolling,
                    fixed=bool(args.long and not args.rolling),
                    json_only=args.json_only,
                    sillytavern=runtime,
                )
            finally:
                if runtime:
                    await runtime.close()

        results = asyncio.run(selected_run())
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(
                {"mode": "live" if args.relay else "offline_stub", "records": results},
                output,
                ensure_ascii=False,
                indent=2,
            )


if __name__ == "__main__":
    main()
