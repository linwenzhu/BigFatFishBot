"""Dedicated model connection. No chat model, retries, redirects, or fallback."""

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass

import httpx

from ..model_provider import configured_models
from ..providers.kimi import STANDARD_RATES, Kimi
from ..settings import KIMI_OFFICIAL, KIMI_STANDARD
from .contracts import Rejected


@dataclass(frozen=True)
class WritingProfile:
    name: str
    key: str
    scope: str
    endpoint: str
    model_id: str
    rates: object
    output: int
    timeout: float


class WritingProvider:
    def __init__(self, settings):
        self.settings = settings

    def verify(self, config, http):
        models, _ = configured_models(self.settings, http)
        entry = models.get(config.profile)
        if not entry or not entry.key_configured or not entry.scope:
            raise Rejected("model_not_configured")
        model = entry.build()
        if (
            not isinstance(model, Kimi)
            or not model.official
            or model.name != KIMI_STANDARD
            or str(model.client.base_url).rstrip("/") != KIMI_OFFICIAL
            or not model.json_mode
            or model.effort != "low"
            or model.reasoning_reserve != 768
            or model.rates != STANDARD_RATES
            or model.client.max_retries != 0
            or not model.capabilities.json_mode
        ):
            raise Rejected("model_contract_unverified")
        return (
            WritingProfile(
                config.profile,
                entry.fingerprint,
                entry.scope,
                KIMI_OFFICIAL,
                model.name,
                model.rates,
                model.output_bound(1800),
                model.timeout,
            ),
            model,
        )

    @asynccontextmanager
    async def open(self, config):
        attempts = 0

        async def outbound(request):
            nonlocal attempts
            expected = KIMI_OFFICIAL + "/chat/completions"
            if attempts or request.method != "POST" or str(request.url) != expected:
                raise Rejected("unexpected_egress")
            payload = json.loads(request.content)
            if (
                payload.get("model") != KIMI_STANDARD
                or payload.get("tools")
                or payload.get("stream")
                or payload.get("max_completion_tokens", payload.get("max_tokens")) != 2568
                or payload.get("response_format") != {"type": "json_object"}
            ):
                raise Rejected("unexpected_egress")
            attempts += 1

        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            transport=httpx.AsyncHTTPTransport(retries=0),
            event_hooks={"request": [outbound]},
        ) as http:
            yield self.verify(config, http)

    async def options(self, config):
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
            try:
                models, _ = configured_models(self.settings, http)
            except (OSError, ValueError):
                return []
            options = []
            for name, entry in models.items():
                if entry.identity.adapter_type != "kimi":
                    continue
                try:
                    self.verify(config.model_copy(update={"profile": name}), http)
                    verified = True
                except (Rejected, ValueError):
                    verified = False
                options.append({"profile": name, "model": entry.model_id, "verified": verified})
            return options

    @property
    def approved(self):
        return self.settings.daily_writing_production_approved
