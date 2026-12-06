"""Pinned SillyTavern Prompt Manager in disposable headless browser contexts."""

import asyncio
import hashlib
import json
import logging
import os
from dataclasses import replace
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import httpx

from .agent.runtime import EvidenceTooLarge
from .conversation import GenerationRequest, GenerationResult, TurnBudget
from .conversation_budget import (
    ContextWindowLimit,
    PromptUse,
    prepared_data,
    size,
    used_history,
    within_limit,
)
from .model import ModelUnavailable
from .persona.dialogue import generate
from .temporal import inject_time_context

SILLYTAVERN_REVISION = "82b64a45c34facbc98ff4b9f33c067d3ccab6a17"
SCRIPT = Path(__file__).with_name("sillytavern_prompt.js").read_text(encoding="utf-8")
WORLD = "bff-visible-world"
READ_POST = {
    "/api/settings/get",
    "/api/characters/all",
    "/api/avatars/get",
    "/api/groups/all",
    "/api/backgrounds/all",
    "/api/backgrounds/folders",
    "/api/image-metadata/all",
    "/api/chats/recent",
}
log = logging.getLogger(__name__)
EXAMPLE_PREFIX = "对话例子只用于模仿写法，不是当前对话、共同经历或正典。"


def _card(request: GenerationRequest, structured: bool) -> dict:
    context = request.context
    assert context is not None
    persona = context.persona
    examples = []
    for example in persona.examples:
        if example.fixed or context.dynamic_examples:
            examples.append(
                "<START>\n"
                + "\n".join(
                    f"{{{{user}}}}: {question}\n{{{{char}}}}: {reply}"
                    for question, reply in example.turns
                )
            )
    return {
        "name": persona.name,
        "description": persona.core,
        "personality": persona.voice,
        "scenario": "\n".join(filter(None, (persona.relationship, persona.scenario))),
        "first_mes": "",
        "mes_example": "\n\n".join(examples),
        "system_prompt": "\n".join(
            filter(
                None,
                (
                    context.rules,
                    EXAMPLE_PREFIX,
                    *persona.principles,
                    context.state_instructions if structured else "",
                ),
            )
        ),
        "post_history_instructions": persona.reminder,
        "character_version": str(request.version),
        "extensions": {"world": WORLD} if context.world_info else {},
    }


def _world(request: GenerationRequest) -> dict:
    assert request.context is not None
    return {
        "entries": {
            str(index): {
                "uid": index,
                "key": list(row.cues),
                "keysecondary": [],
                "content": row.text,
                "disable": False,
                "constant": False,
                "selective": False,
                "order": 100 - index,
                "position": 0,
                "probability": 100,
                "useProbability": False,
                "excludeRecursion": True,
                "preventRecursion": True,
            }
            for index, row in enumerate(request.context.persona.knowledge)
        }
    }


def _bundle(request, structured):
    context = request.context
    assert context
    card = _card(request, structured)
    note = "\n".join(filter(None, (context.prompt, context.persona.scene_note)))
    mandatory = [
        card[key]
        for key in (
            "description",
            "personality",
            "scenario",
            "system_prompt",
            "post_history_instructions",
        )
    ]
    mandatory.extend(
        text
        for example in context.persona.examples
        if example.fixed
        for turn in example.turns
        for text in turn
    )
    try:
        limit, packet = prepared_data(request, [*mandatory, note])
    except (EvidenceTooLarge, ContextWindowLimit):
        if not context.persona.scene_note:
            raise
        note = context.prompt
        limit, packet = prepared_data(request, [*mandatory, note])
    # Preserve room for recent conversation when the optional scene expansion is expensive.
    if context.persona.scene_note and (
        sum(size(field) for field in mandatory)
        + size(note)
        + size(request.text)
        + size(packet.text)
        + request.max_tokens
        + 1000
        > limit
    ):
        note = context.prompt
        limit, packet = prepared_data(request, [*mandatory, note])
    return card, note, packet, limit


def skill_legacy(request, structured):
    """Fallback retains the v2 audience relationship and the same original Skill."""
    context = request.context
    assert context
    card, note, packet, limit = _bundle(request, structured)
    header = "\n".join(
        filter(
            None,
            (card["system_prompt"], card["description"], card["personality"], card["scenario"]),
        )
    )
    base = [{"role": "system", "content": header}]
    for row in context.persona.knowledge:
        if context.world_info and any(
            key.casefold() in request.text.casefold() for key in row.cues
        ):
            optional = {"role": "system", "content": row.text}
            if size(row.text) <= 1300:
                base.append(optional)
    tail = []
    if packet.text:
        tail.append({"role": "user", "content": packet.text})
    tail.extend(
        [
            {
                "role": "system",
                "content": "\n".join(filter(None, (card["post_history_instructions"], note))),
            },
            {"role": "user", "content": request.text},
        ]
    )
    examples = {"role": "system", "content": card["mes_example"]}
    if card["mes_example"] and within_limit([*base, examples, *tail], request, limit - 700):
        base.append(examples)
    while len(base) > 1 and not within_limit([*base, *tail], request, limit):
        base.pop()
    if not within_limit([*base, *tail], request, limit):
        if context.evidence:
            raise EvidenceTooLarge()
        raise ModelUnavailable("Skill fixed context exceeds the turn budget")
    latest = []
    ids = []
    for ident, question, reply in reversed(context.history):
        answer = (
            json.dumps({"reply": reply}, ensure_ascii=False, separators=(",", ":"))
            if structured
            else reply
        )
        pair = [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
        if not within_limit([*base, *pair, *latest, *tail], request, limit):
            break
        latest = pair + latest
        ids.append(ident)
    while True:
        used_ids = tuple(reversed(ids))
        block = context.temporal.block(used_ids) if context.temporal else ""
        messages = inject_time_context([*base, *latest, *tail], block)
        if not block or within_limit(messages, request, limit):
            break
        if not latest:
            if context.evidence:
                raise EvidenceTooLarge()
            raise ModelUnavailable("Skill fixed context exceeds the turn budget")
        # Drop the oldest retained pair when the final block still does not fit.
        latest = latest[2:]
        ids.pop()
    return messages, PromptUse(packet.memory, used_ids, packet.tool_expiry)


def _drop_oldest_history(messages, context, turn_id, structured):
    pair = next(
        (
            (question, reply)
            for identifier, question, reply in context.history
            if identifier == turn_id
        ),
        None,
    )
    if pair is None:
        return messages
    question, reply = pair
    answer = (
        json.dumps({"reply": reply}, ensure_ascii=False, separators=(",", ":"))
        if structured
        else reply
    )
    question = question.replace("\r", "")
    answer = answer.replace("\r", "")
    for index in range(len(messages) - 1):
        if (
            messages[index].get("role") == "user"
            and messages[index].get("content", "").replace("\r", "") == question
            and messages[index + 1].get("role") == "assistant"
            and messages[index + 1].get("content", "").replace("\r", "") == answer
        ):
            del messages[index : index + 2]
            break
    return messages


def finalize_native(messages, used_ids, context, request, limit, structured=False):
    """Add the temporal block after native compilation, dropping old history if needed.

    The native ``maxContext`` is deliberately left untouched so SillyTavern never
    clips a mandatory persona field. If the block pushes the prompt over budget,
    the oldest retained history pair is removed and the block is rebuilt.
    """
    ids = list(used_ids)
    while True:
        block = context.temporal.block(tuple(ids)) if context.temporal else ""
        final = inject_time_context(messages, block)
        if within_limit(final, request, limit):
            return final, tuple(ids)
        if not ids:
            if context.evidence:
                raise EvidenceTooLarge()
            raise ModelUnavailable("Final native prompt exceeds the turn budget")
        oldest = ids.pop(0)
        messages = _drop_oldest_history(messages, context, oldest, structured)


class NativeComposeError(ModelUnavailable):
    pass


PROMPT_MANAGER_HASH = "b0054793b763d92b265f5f487645b68b4eca0867cb5ad6b5deb1034004b2c1cc"


class SillyTavernRuntime:
    """Keep Chromium running, create a clean browser context for each compilation."""

    def __init__(self, url: str, chromium: Path | None = None, parallel: int = 2):
        parsed = urlsplit(url)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or not parsed.port
            or parsed.path not in {"", "/"}
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("SillyTavern runtime must use a dedicated IPv4 loopback origin")
        self.origin = url.rstrip("/")
        self.chromium = chromium
        self.slots = asyncio.Semaphore(parallel)
        self.lock = asyncio.Lock()
        self.driver = self.browser = None
        self.closed = False
        self.last_probe = -float("inf")
        self.probe_failures = 0
        self.compose_failures = 0
        self.open_until = 0.0
        self.last_stage = ""
        self.browser_probe_active = False

    def status(self):
        now = monotonic()
        phase = (
            "closed"
            if self.closed
            else "unreachable"
            if self.probe_failures >= 2
            else "open"
            if now < self.open_until
            else "recovering"
            if self.compose_failures >= 3
            else "unknown"
            if self.last_probe < 0
            else "ready"
        )
        return {
            "state": phase,
            "usable": phase not in {"closed", "unreachable", "open"},
            "compile_failures": self.compose_failures,
            "probe_failures": self.probe_failures,
            "last_stage": self.last_stage,
        }

    async def probe(self):
        now = monotonic()
        if self.closed or now - self.last_probe < 10:
            return
        self.last_probe = now
        before = self.probe_failures
        try:
            async with httpx.AsyncClient(
                trust_env=False, timeout=2, follow_redirects=False
            ) as http:
                response = await http.get(self.origin + "/scripts/PromptManager.js")
            verified = (
                response.status_code == 200
                and hashlib.sha256(response.content).hexdigest() == PROMPT_MANAGER_HASH
            )
        except (OSError, httpx.HTTPError):
            verified = False
        self.probe_failures = 0 if verified else self.probe_failures + 1
        if (before >= 2) != (self.probe_failures >= 2):
            log.info("sillytavern_health_changed", extra={"engine_health": self.status()["state"]})

    def failed(self, stage, error_type, request):
        self.compose_failures += 1
        if self.compose_failures >= 3:
            self.open_until = monotonic() + 45
        self.last_stage = stage
        log.warning(
            "sillytavern_compose_failed",
            extra={
                "engine_stage": stage,
                "error_type": error_type,
                "persona_id": request.persona,
                "persona_version": request.version,
                "engine_health": self.status()["state"],
            },
        )

    async def _get_browser(self):
        async with self.lock:
            if self.closed:
                raise ModelUnavailable("SillyTavern runtime is closed")
            if self.browser is not None and self.browser.is_connected():
                return self.browser
            if self.driver is None:
                try:
                    from playwright.async_api import async_playwright
                except ImportError:
                    raise ModelUnavailable("SillyTavern browser runtime is missing") from None
                self.driver = await async_playwright().start()
            env = {
                name: os.environ[name] for name in ("PATH", "LANG", "TMPDIR") if name in os.environ
            }
            self.browser = await self.driver.chromium.launch(
                headless=True,
                executable_path=str(self.chromium) if self.chromium else None,
                args=["--disable-background-networking"],
                env=env,
            )
            return self.browser

    async def compose(self, request: GenerationRequest, structured: bool) -> list[dict]:
        messages, _ = await self.prepare(request, structured)
        return messages

    async def prepare(self, request: GenerationRequest, structured: bool):
        context = request.context
        if not context:
            raise ModelUnavailable("SillyTavern requires a Core context")
        card, note, packet, limit = _bundle(request, structured)
        # Give SillyTavern the full native budget so mandatory persona fields
        # survive; optional private data and history are trimmed afterwards.
        native_limit = limit
        if native_limit <= request.max_tokens:
            if context.evidence:
                raise EvidenceTooLarge()
            raise ModelUnavailable("SillyTavern context exceeds the turn budget")
        async with self.slots:
            status = self.status()
            if not status["usable"]:
                raise NativeComposeError("SillyTavern circuit is unavailable")
            half_open = status["state"] == "recovering"
            if half_open and self.browser_probe_active:
                raise NativeComposeError("SillyTavern recovery probe in progress")
            if half_open:
                self.browser_probe_active = True
            stage = "browser"

            try:
                async with asyncio.timeout(25):
                    browser = await self._get_browser()
                    isolated = await browser.new_context(service_workers="block")
                    try:

                        async def route_request(route):
                            incoming = route.request
                            if not incoming.url.startswith(self.origin + "/"):
                                return await route.abort()
                            path = urlsplit(incoming.url).path
                            if path.startswith("/api/tokenizers/") and incoming.method == "POST":
                                # Keep the text in the isolated adapter and count conservatively.
                                size = len((incoming.post_data or "").encode())
                                return await route.fulfill(json={"token_count": size + 8})
                            if path in {
                                "/api/horde/status",
                                "/api/horde/text-models",
                                "/api/sd/comfy/workflows",
                                "/api/quick-replies/save",
                                "/api/settings/save",
                            }:
                                return await route.fulfill(
                                    json=[] if path.endswith(("models", "workflows")) else {}
                                )
                            if path == "/api/secrets/read":
                                return await route.fulfill(json={})
                            if path == "/api/worldinfo/get" and incoming.method == "POST":
                                return await route.fulfill(json=_world(request))
                            if incoming.method == "GET" or (
                                incoming.method == "POST" and path in READ_POST
                            ):
                                return await route.continue_()
                            return await route.abort()

                        async def close_socket(socket):
                            await socket.close()

                        await isolated.route_web_socket("**/*", close_socket)
                        await isolated.route("**/*", route_request)
                        stage = "browser_navigation"
                        page = await isolated.new_page()
                        await page.goto(self.origin, wait_until="domcontentloaded")
                        # The transient card below is pushed into an empty app. Never
                        # require a real user's character to exist in an isolated runtime;
                        # wait for first-load init (splash removed) instead.
                        await page.wait_for_function(
                            "async () => Array.isArray((await import('/script.js')).characters)"
                            " && !document.querySelector('.splash-screen')",
                            timeout=15000,
                        )
                        await page.locator("#main_api").select_option("openai", force=True)
                        stage = "prompt_manager"
                        messages = await page.evaluate(
                            SCRIPT,
                            {
                                "card": card,
                                "history": context.history,
                                "input": request.text,
                                "structured": structured,
                                "data": packet.text,
                                "note": note,
                                "maxContext": native_limit,
                                "maxTokens": request.max_tokens,
                            },
                        )
                    finally:
                        await isolated.close()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.failed(stage, type(exc).__name__, request)
                raise NativeComposeError("SillyTavern native composition failed") from None
            finally:
                if half_open:
                    self.browser_probe_active = False
        system = "\n".join(row["content"] for row in messages if row["role"] == "system")
        persona = context.persona
        required = (
            context.rules,
            persona.core,
            persona.voice,
            persona.relationship,
            persona.scenario,
            persona.reminder,
            note,
            *(
                text
                for example in persona.examples
                if example.fixed
                for turn in example.turns
                for text in turn
            ),
        )
        if not all(value in system for value in required if value):
            self.failed("mandatory_fields", "MissingPromptFields", request)
            raise NativeComposeError("Native composition dropped a required role field or example")
        used_ids = used_history(context, messages, structured)
        messages, used_ids = finalize_native(
            messages, used_ids, context, request, limit, structured
        )
        self.compose_failures = 0
        self.open_until = 0
        self.last_stage = ""
        used = PromptUse(packet.memory, used_ids, packet.tool_expiry)
        return messages, used

    async def close(self):
        async with self.lock:
            self.closed = True
            try:
                if self.browser:
                    await self.browser.close()
            finally:
                if self.driver:
                    await self.driver.stop()


class SillyTavernEngine:
    engine_version = SILLYTAVERN_REVISION

    def __init__(self, runtime: SillyTavernRuntime):
        self.runtime = runtime

    async def generate(self, request: GenerationRequest, budget: TurnBudget) -> GenerationResult:
        used = None

        async def compose(structured):
            nonlocal used
            messages, used = await self.runtime.prepare(request, structured)
            return messages

        reply = GenerationResult(
            *await generate(
                budget,
                request.user,
                request.text,
                request.events,
                compose,
                max_tokens=request.max_tokens,
                model_options=dict(request.model_options),
                narrative=request.narrative,
                plot=request.plot,
                director=request.director,
                purpose=request.purpose,
            )
        )
        return replace(reply, context_used=used)

    async def close(self):
        # Browser is shared by both persona engines. The owning Core process closes it.
        pass
