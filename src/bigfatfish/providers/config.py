"""Validated private provider configuration and the public model capability contract."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, field_validator

from ..files import read_private
from ..model import MODEL_ID, ModelCapabilityError, ModelRates
from ..settings import PROFILE_ID_PATTERN, Settings

Identifier = Annotated[str, Field(pattern=PROFILE_ID_PATTERN)]


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Capabilities(Config):
    json_mode: bool = False
    json_schema: bool = False
    function_calling: bool = False
    streaming: bool = False
    reasoning: bool = False
    temperature: bool = False
    top_p: bool = False
    cache_usage: bool = False
    model_catalog: bool = False
    context_window: int | None = Field(None, gt=0)
    max_output_tokens: int | None = Field(None, gt=0)
    native_web_search: bool = False

    def validate_request(self, options, *, output, input_tokens=0):
        checks = (
            (options.get("json_mode"), self.json_mode, "json_mode"),
            (options.get("json_schema") is not None, self.json_schema, "json_schema"),
            (
                any(tool.get("type") == "function" for tool in options.get("tools") or ()),
                self.function_calling,
                "function_calling",
            ),
            (
                any(tool.get("type") != "function" for tool in options.get("tools") or ()),
                self.native_web_search,
                "native_web_search",
            ),
            (
                self.max_output_tokens is not None and output > self.max_output_tokens,
                False,
                "output_limit",
            ),
            (
                self.context_window is not None and input_tokens + output > self.context_window,
                False,
                "context_limit",
            ),
        )
        for requested, supported, capability in checks:
            if requested and not supported:
                raise ModelCapabilityError(f"model_capability_incompatible:{capability}")


class Connection(Config):
    adapter_type: Identifier
    display_name: str = Field(min_length=1, max_length=64)
    base_url: HttpUrl
    api_key_file: Path
    timeout: float = Field(90, gt=0, le=120)
    proxy: str | None = None

    @field_validator("base_url")
    @classmethod
    def https_only(cls, value):
        return Settings.require_https(value)

    @field_validator("api_key_file")
    @classmethod
    def absolute_key(cls, value):
        if not value.is_absolute():
            raise ValueError("API 凭证引用须使用本机绝对路径")
        return value

    @field_validator("proxy")
    @classmethod
    def loopback_proxy(cls, value):
        if value is None:
            return None
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname not in {"127.0.0.1", "::1", "localhost"}
            or not parsed.port
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("模型代理须为本机回环 HTTP(S) 地址")
        return value

    def key(self):
        try:
            value = read_private(self.api_key_file, limit=4097).strip()
        except OSError:
            raise ValueError("模型 API 凭证文件不可用") from None
        if not value or len(value) > 4096 or any(c.isspace() for c in value):
            raise ValueError("模型 API 凭证文件无有效密钥")
        return value


class Prices(Config):
    input: int = Field(gt=0, le=1_000_000_000_000)
    output: int = Field(gt=0, le=1_000_000_000_000)
    cached: int = Field(ge=0, le=1_000_000_000_000)
    write: int = Field(ge=0, le=1_000_000_000_000)

    def rates(self):
        return ModelRates(**self.model_dump())


class Profile(Config):
    provider_id: Identifier
    model_id: str
    response_model_ids: frozenset[str] = frozenset()
    capabilities: Capabilities | None = None
    rates: Prices | None = None
    token_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    reasoning_effort: str | None = Field(None, pattern=r"^[a-z0-9_-]{1,32}$")
    reasoning_reserve: int = Field(0, ge=0, le=8192)

    @field_validator("model_id")
    @classmethod
    def model_identifier(cls, value):
        if not MODEL_ID.fullmatch(value):
            raise ValueError("模型 ID 格式无效")
        return value

    @field_validator("response_model_ids")
    @classmethod
    def response_ids(cls, value):
        for identifier in value:
            cls.model_identifier(identifier)
        return value


@dataclass(frozen=True)
class Identity:
    adapter_type: str
    provider_id: str
    profile_id: str
    display_name: str
    endpoint: str


@dataclass(frozen=True)
class CatalogEntry:
    model_id: str
    aliases: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    context_window: int | None = None
    accepts_chat: bool | None = None


class Profiles(Config):
    active_profile: Identifier | None = None
    providers: dict[Identifier, Connection]
    profiles: dict[Identifier, Profile]

    @classmethod
    def load(cls, path):
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("模型配置包含重复字段或标识")
                result[key] = value
            return result

        if not path.is_absolute():
            raise ValueError("MODEL_PROFILES_FILE 须使用本机绝对路径")
        raw = read_private(path, limit=262145)
        if len(raw) > 262144:
            raise ValueError("模型配置超过大小限制")
        try:
            return cls.model_validate(json.loads(raw, object_pairs_hook=unique_pairs))
        except (ValidationError, json.JSONDecodeError) as error:
            raise ValueError("模型配置格式无效，请核对 D15 配置示例") from error


def endpoint_scope(provider_id, endpoint):
    return hashlib.sha256(f"d15:{provider_id}:{endpoint}".encode()).hexdigest()
