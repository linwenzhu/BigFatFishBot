"""Run actual SillyTavern client composition against a browser-side transport stub."""

import argparse
import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

from research.dialogue_quality.cases import load_cases

STUB = "D11 SillyTavern 传输标记。"


def handler(records: list):
    async def respond(route):
        records.append(route.request.post_data_json)
        await route.fulfill(json={"choices": [{"message": {"role": "assistant", "content": STUB}}]})

    return respond


async def capture(chromium: Path, cards: Path, output: Path, port: int) -> None:
    origin = f"http://127.0.0.1:{port}"
    cases = [case for case in load_cases("screening") if case.id in {"d11-s01", "d11-s02"}]
    rows = []
    async with async_playwright() as browser_engine:
        browser = await browser_engine.chromium.launch(executable_path=str(chromium), headless=True)
        for case in cases:
            page = await browser.new_page()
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
                """async ({avatar, history, input}) => {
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
                {"avatar": avatar, "history": case.history, "input": case.user},
            )
            requests = []

            respond = handler(requests)
            pattern = "**/api/backends/chat-completions/generate"
            await page.route(pattern, respond)
            async with asyncio.timeout(25):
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
            for field in ("description", "personality", "scenario", "post_history_instructions"):
                assert card["data"][field].splitlines()[0] in request_text, (case.id, field)
            for pair in case.history:
                assert all(line in request_text for line in pair), (case.id, "history")
            assert requests[0]["model"] == "deepseek-flash"
            assert not requests[0].get("enable_web_search")
            assert not requests[0].get("tools")
            assert returned == STUB, (case.id, returned)
            rows.append({"id": case.id, "wire": requests[0], "raw": STUB, "returned": returned})
            await page.close()
        await browser.close()
    with output.open("x", encoding="utf-8") as result:
        json.dump(
            {"mode": "native_frontend_offline_stub", "records": rows}, result, ensure_ascii=False
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", type=Path, required=True)
    parser.add_argument("--cards", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18741)
    args = parser.parse_args()
    asyncio.run(capture(args.chromium, args.cards, args.output, args.port))


if __name__ == "__main__":
    main()
