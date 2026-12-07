"""Dedicated model connection. No chat model, retries, redirects, or fallback."""

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from ..model import ModelRates
from ..model_provider import configured_models
from ..providers.config import Profiles
from ..providers.kimi import STANDARD_RATES, Kimi
from ..settings import KIMI_OFFICIAL, KIMI_STANDARD
from .contracts import Rejected
from .mistral import (
    CNY_PER_USD,
    MISTRAL_ENDPOINT,
    MISTRAL_MODEL,
    MISTRAL_PROFILE,
    MISTRAL_RATES,
    MISTRAL_RESERVE,
    MistralWriting,
)
from .skill import digest
from .writer import VISIBLE_TOKENS

KIMI_CHINA = "https://api.moonshot.cn/v1"


@dataclass(frozen=True)
class WritingProfile:
    name: str
    key: str
    scope: str
    endpoint: str
    model_id: str
    rates: ModelRates
    output: int
    timeout: float
    currency: str = "USD"
    fx_ppm: int = 1_000_000
    fx_basis: str = "USD"
    fx_until: float | None = None
    token_field: str = "max_tokens"
    manual_only: bool = False

    def system_cost(self, amount):
        return (amount * self.fx_ppm + 999_999) // 1_000_000

    def valid_fx(self, now):
        return self.fx_until is None or now < self.fx_until


class WritingProvider:
    def __init__(self, settings):
        self.dedicated = settings.daily_writing_profiles_file is not None
        self.settings = (
            settings.model_copy(
                update={
                    "model_profiles_file": settings.daily_writing_profiles_file,
                    "model_provider": "deepseek",
                }
            )
            if self.dedicated
            else settings
        )

    def verify(self, config, http):
        models, _ = configured_models(self.settings, http)
        entry = models.get(config.profile)
        if not entry or not entry.key_configured or not entry.scope:
            raise Rejected("model_not_configured")
        if config.profile == MISTRAL_PROFILE:
            return self.verify_mistral(config, entry, http)
        model = entry.build()
        endpoint = str(model.client.base_url).rstrip("/") if isinstance(model, Kimi) else ""
        if (
            not isinstance(model, Kimi)
            or endpoint not in {KIMI_OFFICIAL, KIMI_CHINA}
            or model.official != (endpoint == KIMI_OFFICIAL)
            or model.name != KIMI_STANDARD
            or model.allowed_ids != {KIMI_STANDARD}
            or not model.json_mode
            or model.effort != "low"
            or model.reasoning_reserve != 768
            or model.client.max_retries != 0
            or not model.capabilities.json_mode
            or model.token_field
            != ("max_tokens" if endpoint == KIMI_CHINA else "max_completion_tokens")
            or (endpoint == KIMI_OFFICIAL and model.rates != STANDARD_RATES)
        ):
            raise Rejected("model_contract_unverified")
        currency = "CNY" if endpoint == KIMI_CHINA else "USD"
        fx, basis, until = self.currency_terms(currency)
        key = (
            entry.fingerprint
            if currency == "USD"
            else digest(repr((entry.fingerprint, model.rates, currency, fx, basis)).encode())
        )
        return WritingProfile(
            config.profile,
            key,
            entry.scope,
            endpoint,
            model.name,
            model.rates,
            model.output_bound(VISIBLE_TOKENS),
            model.timeout,
            currency,
            fx,
            basis,
            until,
            model.token_field,
        ), model

    def currency_terms(self, currency):
        if currency == "USD":
            return 1_000_000, "USD", None
        if self.approved and not self.dedicated:
            raise Rejected("writing_profile_not_isolated")
        settings = self.settings
        if not (
            settings.daily_writing_fx_usd_per_cny_ppm
            and settings.daily_writing_fx_valid_until
            and settings.daily_writing_fx_basis
        ):
            raise Rejected("fx_missing")
        until = settings.daily_writing_fx_valid_until.timestamp()
        if datetime.now(timezone.utc).timestamp() >= until:
            raise Rejected("fx_expired")
        return settings.daily_writing_fx_usd_per_cny_ppm, settings.daily_writing_fx_basis, until

    def verify_mistral(self, config, entry, http):
        if (
            not self.dedicated
            or entry.identity.adapter_type != "openai-compatible"
            or entry.identity.endpoint != MISTRAL_ENDPOINT
            or entry.model_id != MISTRAL_MODEL
        ):
            raise Rejected("model_contract_unverified")
        profiles = Profiles.load(self.settings.model_profiles_file)
        spec = profiles.profiles[config.profile]
        connection = profiles.providers[spec.provider_id]
        if (
            spec.rates is None
            or spec.rates.rates() != MISTRAL_RATES
            or spec.token_field != "max_tokens"
            or spec.reasoning_effort != "low"
            or spec.reasoning_reserve != MISTRAL_RESERVE
            or spec.capabilities is None
            or not spec.capabilities.json_mode
            or not spec.capabilities.reasoning
        ):
            raise Rejected("model_contract_unverified")
        currency = config.currency
        fx, basis, until = self.currency_terms(currency)
        rates = MISTRAL_RATES
        if currency == "CNY":
            rates = ModelRates(
                *(getattr(rates, k) * CNY_PER_USD for k in ("input", "output", "cached", "write"))
            )
            basis = f"aihubmix-{CNY_PER_USD}-cny-per-usd;{basis}"
        # Consent is for this service, model and purpose. Accounting changes do not widen it.
        key = digest(f"daily-writing:{entry.fingerprint}".encode())
        profile = WritingProfile(
            config.profile,
            key,
            entry.scope,
            MISTRAL_ENDPOINT,
            MISTRAL_MODEL,
            rates,
            VISIBLE_TOKENS + MISTRAL_RESERVE,
            entry.timeout,
            currency,
            fx,
            basis,
            until,
            "max_tokens",
            True,
        )
        return profile, MistralWriting(http, connection.key(), entry.timeout)

    def proxy_for(self, name):
        path = self.settings.model_profiles_file
        if path:
            profiles = Profiles.load(path)
            profile = profiles.profiles.get(name)
            if profile:
                return profiles.providers[profile.provider_id].proxy
        return None

    @asynccontextmanager
    async def open(self, config):
        attempts = 0
        profile = None

        async def outbound(request):
            nonlocal attempts
            expected = profile.endpoint + "/chat/completions" if profile else None
            if attempts or request.method != "POST" or str(request.url) != expected:
                raise Rejected("unexpected_egress")
            payload = json.loads(request.content)
            if (
                payload.get("model") != profile.model_id
                or payload.get("tools")
                or payload.get("stream")
                or payload.get("reasoning_effort") != "low"
                or payload.get(profile.token_field) != profile.output
                or ({"max_completion_tokens", "max_tokens"} & payload.keys())
                != {profile.token_field}
                or not profile.valid_fx(datetime.now(timezone.utc).timestamp())
                or payload.get("response_format") != {"type": "json_object"}
            ):
                raise Rejected("unexpected_egress")
            authorize = getattr(model, "writing_authorize", None)
            if authorize is not None and not await authorize():
                raise Rejected("authorization_changed")
            attempts += 1

        proxy = self.proxy_for(config.profile)
        transport = (
            httpx.AsyncHTTPTransport(proxy=proxy, retries=0)
            if proxy
            else httpx.AsyncHTTPTransport(retries=0)
        )
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            transport=transport,
            event_hooks={"request": [outbound]},
        ) as http:
            profile, model = self.verify(config, http)
            yield profile, model

    async def options(self, config):
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
            try:
                models, _ = configured_models(self.settings, http)
            except (OSError, ValueError):
                return []
            options = []
            for name, entry in models.items():
                if entry.identity.adapter_type != "kimi" and name != MISTRAL_PROFILE:
                    continue
                try:
                    self.verify(config.model_copy(update={"profile": name}), http)
                    verified = True
                except (Rejected, ValueError):
                    verified = False
                options.append(
                    {
                        "profile": name,
                        "model": entry.model_id,
                        "verified": verified,
                        "manual_only": name == MISTRAL_PROFILE,
                    }
                )
            return options

    @property
    def approved(self):
        return self.settings.daily_writing_production_approved
