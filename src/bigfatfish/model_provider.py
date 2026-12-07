"""The trusted provider registry and model factory used by CLI and Unified Core."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import httpx

from .files import read_private
from .model import ChatModel, ModelRates
from .providers.compatible import CompatibleProvider
from .providers.config import (
    Capabilities,
    CatalogEntry,
    Connection,
    Identity,
    Profile,
    Profiles,
    endpoint_scope,
)
from .providers.deepseek import (
    build_configured_deepseek,
    build_legacy_deepseek,
    deepseek_consent_scope,
)
from .providers.kimi import build_configured_kimi, build_legacy_kimi, kimi_consent_scope
from .providers.mistral import MistralProvider
from .settings import Settings


class ProviderModel(ChatModel, Protocol):
    capabilities: Capabilities
    rates: ModelRates
    timeout: float
    last_model_id: str | None
    identity: Identity
    provider: str
    profile_id: str
    consent_scope: str | None
    requires_cost_limit: bool

    def output_bound(self, max_tokens: int) -> int: ...
    def quality_options(self, max_tokens: int, options: dict) -> dict: ...
    async def catalog(self) -> tuple[CatalogEntry, ...]: ...


@dataclass(frozen=True)
class Legacy:
    adapter_type: str
    label: str
    build: Callable[[Settings, httpx.AsyncClient], ProviderModel]
    consent_scope: Callable[[str], str | None]


class ProviderRegistry:
    def __init__(self):
        self.adapters: dict[
            str, Callable[[Connection, Profile, httpx.AsyncClient], ProviderModel]
        ] = {}
        self.legacy: dict[str, Legacy] = {}

    def register(self, name, factory):
        if name in self.adapters or name in self.legacy:
            raise ValueError(f"重复注册模型适配器 {name}")
        self.adapters[name] = factory

    def resolve(self, name):
        try:
            return self.adapters[name]
        except KeyError:
            raise ValueError(f"未知模型适配器 {name}") from None


def default_registry():
    registry = ProviderRegistry()
    registry.register("openai-compatible", CompatibleProvider)
    registry.register("mistral", MistralProvider)
    registry.register("deepseek", build_configured_deepseek)
    registry.register("kimi", build_configured_kimi)
    registry.legacy.update(
        deepseek=Legacy("deepseek", "DeepSeek", build_legacy_deepseek, deepseek_consent_scope),
        kimi=Legacy("kimi", "Kimi", build_legacy_kimi, kimi_consent_scope),
    )
    return registry


@dataclass(frozen=True)
class ConfiguredModel:
    identity: Identity
    model_id: str
    timeout: float
    factory: Callable[[], ProviderModel]
    requires_probe: bool = False
    requires_cost_limit: bool = False
    scope: str | None = None
    key_configured: bool = False
    fallback_rates: ModelRates | None = None

    def build(self) -> ProviderModel:
        model = self.factory()
        model.identity = self.identity
        model.provider = self.identity.provider_id
        model.profile_id = self.identity.profile_id
        model.consent_scope = self.scope
        model.requires_cost_limit = self.requires_cost_limit
        return model

    @property
    def fingerprint(self):
        return hashlib.sha256(f"{self.identity!r}:{self.model_id}".encode()).hexdigest()


def configured_models(settings, http, registry=None, *, select_transport=None):
    def build_configured(adapter, connection, profile):
        if not connection.proxy:
            client = http
        elif select_transport is not None:
            client = select_transport(connection.proxy)
        elif hasattr(http, "for_proxy"):
            client = http.for_proxy(connection.proxy)
        else:
            raise ValueError("带代理的模型配置需要显式管理的 HTTP 连接")
        return adapter(connection, profile, client)

    registry = registry or default_registry()
    configured = {}
    for name, entry in registry.legacy.items():
        endpoint = str(getattr(settings, name + "_base_url")).rstrip("/")
        key = getattr(settings, name + "_api_key")
        scope = entry.consent_scope(endpoint)
        configured[name] = ConfiguredModel(
            Identity(entry.adapter_type, name, name, entry.label, endpoint),
            getattr(settings, name + "_model"),
            getattr(settings, name + "_timeout"),
            lambda entry=entry: entry.build(settings, http),
            requires_probe=bool(scope),
            requires_cost_limit=bool(scope),
            scope=scope,
            key_configured=bool(key and key.get_secret_value().strip()),
            fallback_rates=ModelRates(
                settings.input_price_micros_per_million, settings.output_price_micros_per_million
            )
            if not scope
            else None,
        )
    active = settings.model_provider
    if settings.model_profiles_file:
        config = Profiles.load(settings.model_profiles_file)
        if (configured.keys() & config.profiles.keys()) or (
            (registry.legacy.keys() | {"all"}) & config.providers.keys()
        ):
            raise ValueError("新配置不能复用旧版保留的供应商或配置 ID")
        adapters = {
            name: registry.resolve(connection.adapter_type)
            for name, connection in config.providers.items()
        }
        if config.active_profile:
            if active != "deepseek" and active != config.active_profile:
                raise ValueError("MODEL_PROVIDER 与 active_profile 冲突")
            active = config.active_profile
        for name, profile in config.profiles.items():
            connection = config.providers.get(profile.provider_id)
            if connection is None:
                raise ValueError(f"模型配置 {name} 引用了未配置的供应商")
            adapter = adapters[profile.provider_id]
            endpoint = str(connection.base_url).rstrip("/")
            try:
                connection.key()
                key_configured = True
            except ValueError:
                key_configured = False
            configured[name] = ConfiguredModel(
                Identity(
                    connection.adapter_type,
                    profile.provider_id,
                    name,
                    connection.display_name,
                    endpoint,
                ),
                profile.model_id,
                connection.timeout,
                lambda adapter=adapter, connection=connection, profile=profile: build_configured(
                    adapter, connection, profile
                ),
                requires_probe=True,
                requires_cost_limit=True,
                scope=endpoint_scope(profile.provider_id, endpoint),
                key_configured=key_configured,
            )
    if active not in configured:
        raise ValueError(f"未知模型配置 {active}")
    return configured, active


def selection(settings, profiles, default):
    path = settings.model_selection_file
    if path is None:
        return default, None
    if not path.is_absolute():
        raise ValueError("MODEL_SELECTION_FILE 需要本机绝对路径")
    try:
        state = json.loads(read_private(path, limit=2048))
    except FileNotFoundError:
        if path.is_symlink():
            raise ValueError("模型选择文件不能使用符号链接") from None
        return default, None
    if isinstance(state, dict) and set(state) == {"provider"}:
        active = state["provider"]
        if isinstance(active, str) and active in profiles and active in {"deepseek", "kimi"}:
            return active, None
    if isinstance(state, dict) and set(state) == {
        "profile_id",
        "fingerprint",
        "previous",
        "previous_fingerprint",
    }:
        active = state["profile_id"]
        previous = state["previous"]
        if (
            isinstance(active, str)
            and active in profiles
            and profiles[active].fingerprint == state["fingerprint"]
            and (previous is None or isinstance(previous, str))
        ):
            previous_valid = (
                previous in profiles
                and profiles[previous].fingerprint == state["previous_fingerprint"]
            )
            return active, previous if previous_valid else None
    raise ValueError("模型选择文件无效或配置已变更，请显式复核后重新选择")


def build_model(settings, http, provider=None, *, registry=None):
    profiles, default = configured_models(settings, http, registry)
    name = provider or selection(settings, profiles, default)[0]
    if name not in profiles:
        raise ValueError(f"未知模型配置 {name}")
    return profiles[name].build()
