"""Run actual SillyTavern client composition against a browser-side transport stub."""

import argparse
import asyncio
import json
from pathlib import Path
from time import monotonic

from playwright.async_api import async_playwright

from research.dialogue_quality.cards import convert, original
from research.dialogue_quality.cases import load_cases, long_cases
from research.dialogue_quality.experiment import PREFLIGHT_SENTINEL
from research.dialogue_quality.relay import relay_access

STUB = "D11 SillyTavern 传输标记。"


def handler(records: list, *, forwarded: bool):
    async def respond(route):
        body = route.request.post_data_json
        body.pop("custom_include_headers", None)
        records.append(body)
        if forwarded:
            answer = await route.fetch(max_retries=0, timeout=70_000)
            await route.fulfill(response=answer)
        else:
            await route.fulfill(
                json={"choices": [{"message": {"role": "assistant", "content": STUB}}]}
            )

    return respond


async def capture(
    chromium: Path,
    cards: Path,
    output: Path,
    port: int,
    *,
    relay: str | None = None,
    full_card: bool = False,
    all_cases: bool = False,
    scope_ids: tuple[str, ...] = (),
    dataset: str = "screening",
    long_group: str | None = None,
    rolling: bool = False,
) -> None:
    origin = f"http://127.0.0.1:{port}"
    relay_origin, token = relay_access(relay) if relay else ("", "")
    cases = dict(long_cases(fixed=not rolling))[long_group] if long_group else load_cases(dataset)
    previous = []
    engine = "sillytavern-full" if full_card else "sillytavern"
    if scope_ids:
        cases = [case for case in cases if case.id in scope_ids]
    elif not all_cases and dataset == "screening" and not long_group:
        cases = cases[:2]
    rows = []
    async with async_playwright() as browser_engine:
        browser = await browser_engine.chromium.launch(executable_path=str(chromium), headless=True)
        for case in cases:
            if long_group and rolling:
                case = case.model_copy(update={"history": tuple(previous)})
            scope = case.id + ("-fixed" if long_group and not rolling else "")
            page = await browser.new_page()
            try:
                await page.route(
                    "**/*",
                    lambda route: (
                        route.continue_()
                        if route.request.url.startswith(origin + "/")
                        else route.abort()
                    ),
                )
                await page.goto(origin, wait_until="domcontentloaded")
                await page.wait_for_function(
                    "async () => Boolean((await import('/script.js')).characters.length)",
                    timeout=20000,
                )
                card_name = f"{case.role}-card-v2.json"
                card = json.loads((cards / card_name).read_text(encoding="utf-8"))
                if not full_card:
                    card = convert(
                        original(case.role), fictional_peer="lin_zhaowan", examples_for=case
                    )["card-v2"]
                avatar = await page.evaluate(
                    """async ({card, fileName}) => {
                        const app = await import('/script.js');
                        const form = new FormData();
                        form.append('avatar', new File([JSON.stringify(card)], fileName));
                        form.append('file_type', 'json');
                        const res = await fetch('/api/characters/import', {
                            method: 'POST',
                            body: form,
                            headers: app.getRequestHeaders({omitContentType: true}),
                        });
                        if (!res.ok) throw Error('Card import failed: ' + res.status);
                        const result = await res.json();
                        await app.getCharacters();
                        return result.file_name + '.png';
                    }""",
                    {"card": card, "fileName": card_name},
                )
                await page.locator("#main_api").select_option("openai", force=True)
                await page.evaluate(
                    """async ({avatar, history, input, relayUrl, token}) => {
                        const app = await import('/script.js');
                        const {oai_settings} = await import('/scripts/openai.js');
                        const {power_user} = await import('/scripts/power-user.js');
                        const id = app.characters.findIndex(x => x.avatar === avatar);
                        if (id < 0) throw Error('Imported character avatar missing');
                        await app.unshallowCharacter(id);
                        await app.selectCharacterById(id, {switchMenu: false});
                        if (!app.getCharacterCardFields().description) {
                            throw Error('Selected character description missing');
                        }
                        power_user.prefer_character_prompt = true;
                        power_user.prefer_character_jailbreak = true;
                        oai_settings.stream_openai = false;
                        oai_settings.chat_completion_source = 'custom';
                        oai_settings.custom_model = 'deepseek-flash';
                        if (relayUrl) {
                            oai_settings.custom_url = relayUrl;
                            oai_settings.custom_include_headers = 'Authorization: Bearer ' + token;
                            oai_settings.custom_include_body = 'thinking: {type: disabled}';
                        }
                        oai_settings.enable_web_search = false;
                        oai_settings.function_calling = false;
                        app.setOnlineStatus('d11-offline');
                        const name = app.characters[id].name;
                        app.chat.splice(0);
                        for (const [user, assistant] of history) {
                            app.chat.push({name: 'User', is_user: true, mes: user, extra: {}});
                            app.chat.push({name, is_user: false, mes: assistant, extra: {}});
                        }
                        app.chat.push({name: 'User', is_user: true, mes: input, extra: {}});
                        oai_settings.openai_max_context = 16000;
                        oai_settings.openai_max_tokens = 900;
                    }""",
                    {
                        "avatar": avatar,
                        "history": case.history,
                        "input": case.user,
                        "relayUrl": f"{relay_origin}/{engine}/{scope}/v1" if relay else "",
                        "token": token,
                    },
                )
                requests = []

                respond = handler(requests, forwarded=bool(relay))
                pattern = "**/api/backends/chat-completions/generate"
                await page.route(pattern, respond)
                started = monotonic()
                async with asyncio.timeout(80 if relay else 25):
                    returned = await page.evaluate(
                        """async () => {
                            const app = await import('/script.js');
                            const api = await import('/scripts/openai.js');
                            const wi = await import('/scripts/world-info.js');
                            const fields = app.getCharacterCardFields();
                            const manager = api.setupChatCompletionPromptManager(api.oai_settings);
                            manager.handleCharacterSelected({detail: {id: app.this_chid}});
                            manager.sanitizeServiceSettings();
                            const required = ['chatHistory', 'charDescription', 'charPersonality',
                                'scenario', 'dialogueExamples', 'main', 'jailbreak'];
                            const order = manager.getPromptOrderForCharacter(manager.activeCharacter);
                            for (const key of required) {
                                const entry = order.find(row => row.identifier === key);
                                if (entry) entry.enabled = true;
                                else order.push({identifier: key, enabled: true});
                            }
                            const lore = await wi.getWorldInfoPrompt(
                                app.chat.map(turn => turn.mes).reverse(), 16000, true, {},
                            );
                            const [messages] = await api.prepareOpenAIMessages({
                                name2: app.name2,
                                charDescription: fields.description,
                                charPersonality: fields.personality,
                                scenario: fields.scenario,
                                worldInfoBefore: lore.worldInfoBefore,
                                worldInfoAfter: lore.worldInfoAfter,
                                extensionPrompts: {},
                                type: 'normal',
                                systemPromptOverride: fields.system,
                                jailbreakPromptOverride: fields.jailbreak,
                                messages: api.setOpenAIMessages(app.chat),
                                messageExamples: api.setOpenAIMessageExamples(
                                    app.parseMesExamples(fields.mesExamples, false),
                                ),
                            }, false);
                            if (manager.error) throw Error('Prompt Manager: ' + manager.error);
                            if (!messages.some(message => message.role === 'user')) {
                                const names = manager.getPromptCollection('normal').collection
                                    .map(prompt => prompt.identifier);
                                throw Error('History missing: ' + JSON.stringify({
                                    markers: names, history: app.chat.length,
                                }));
                            }
                            const completion = await api.sendOpenAIRequest('normal', messages);
                            return completion.choices[0].message.content;
                        }"""
                    )
                end_to_end_ms = round((monotonic() - started) * 1000)
                await page.unroute(pattern, respond)
                assert len(requests) == 1, (case.id, len(requests))
                assert case.user in json.dumps(requests, ensure_ascii=False), (
                    case.id,
                    list(requests[0]),
                    [
                        (m.get("role"), str(m.get("content", ""))[:70])
                        for m in requests[0].get("messages", [])[-6:]
                    ],
                )
                request_text = json.dumps(requests[0]["messages"], ensure_ascii=False)
                for field in (
                    "description",
                    "personality",
                    "scenario",
                    "post_history_instructions",
                ):
                    assert card["data"][field].splitlines()[0] in request_text, (case.id, field)
                for pair in case.history:
                    assert all(line in request_text for line in pair), (case.id, "history")
                assert requests[0]["model"] == "deepseek-flash"
                assert not requests[0].get("enable_web_search")
                assert not requests[0].get("tools")
                if not relay:
                    assert returned == STUB, (case.id, returned)
                if long_group and rolling and returned:
                    previous.append((case.user, returned))
                rows.append(
                    {
                        "id": case.id,
                        "case_id": case.id,
                        "engine": engine,
                        "status": "real_model"
                        if relay and returned and PREFLIGHT_SENTINEL not in returned
                        else "offline_stub"
                        if PREFLIGHT_SENTINEL in returned
                        else "failed"
                        if relay
                        else "offline_stub",
                        "wire": requests[0],
                        "reply": returned,
                        "returned": returned,
                        "end_to_end_ms": end_to_end_ms,
                    }
                )
            except Exception as error:
                rows.append(
                    {
                        "id": case.id,
                        "case_id": case.id,
                        "engine": engine,
                        "status": "failed",
                        "reply": "",
                        "error": type(error).__name__,
                    }
                )
            finally:
                await page.close()
        await browser.close()
    with output.open("x", encoding="utf-8") as result:
        json.dump(
            {
                "mode": "native_server_relay" if relay else "native_frontend_offline_stub",
                "records": rows,
            },
            result,
            ensure_ascii=False,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", type=Path, required=True)
    parser.add_argument("--cards", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18741)
    parser.add_argument("--relay")
    parser.add_argument("--full-card", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--set", choices=("screening", "holdout"), default="screening")
    parser.add_argument("--long")
    parser.add_argument("--rolling", action="store_true")
    args = parser.parse_args()
    asyncio.run(
        capture(
            args.chromium,
            args.cards,
            args.output,
            args.port,
            relay=args.relay,
            full_card=args.full_card,
            all_cases=args.all,
            scope_ids=tuple(args.case),
            dataset=args.set,
            long_group=args.long,
            rolling=args.rolling,
        )
    )


if __name__ == "__main__":
    main()
