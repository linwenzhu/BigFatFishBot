"""OpenAI-compatible Chat Completions with explicit per-model capabilities and pricing."""

import asyncio
import logging

import httpx

from ..model import (
    Completion,
    EmptyCompletion,
    ModelCapabilityError,
    ModelRateLimited,
    ModelTimeout,
    ModelUnavailable,
    ToolCall,
)
from .config import CatalogEntry
from .openai import actual_id

log = logging.getLogger(__name__)


def objects(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def mapping(value):
    return value if isinstance(value, dict) else {}


def token_count(value, maximum):
    return value if type(value) is int and 0 <= value <= maximum else None


def normalize_usage(usage):
    usage = mapping(usage)
    prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if type(prompt) is not int or prompt <= 0 or type(output) is not int or output < 0:
        return 0, 0, None, None, None
    details = mapping(usage.get("prompt_tokens_details"))
    cached = token_count(details.get("cached_tokens"), prompt)
    written = token_count(details.get("cache_write_tokens"), prompt - (cached or 0))
    reasoning = token_count(
        mapping(usage.get("completion_tokens_details")).get("reasoning_tokens"), output
    )
    return prompt, output, cached, written, reasoning


def parse_calls(message):
    calls = []
    for call in objects(message.get("tool_calls")):
        function = mapping(call.get("function"))
        fields = call.get("id"), function.get("name"), function.get("arguments")
        if call.get("type", "function") == "function" and all(
            isinstance(field, str) and field for field in fields
        ):
            calls.append(ToolCall(*fields))
    return tuple(calls)


class CompatibleProvider:
    last_model_id = None

    def __init__(self, connection, profile, http):
        if profile.capabilities is None or profile.rates is None:
            raise ValueError("兼容供应商须显式配置每个模型的能力和四项费率")
        if (
            profile.reasoning_effort or profile.reasoning_reserve
        ) and not profile.capabilities.reasoning:
            raise ValueError("配置推理参数时必须显式声明模型支持推理")
        if profile.capabilities.native_web_search:
            raise ValueError("通用兼容适配器不实现原生联网搜索")
        self.http = http
        if getattr(connection, "proxy", None):
            self.http = httpx.AsyncClient(
                proxy=connection.proxy,
                trust_env=False,
                follow_redirects=False,
                timeout=connection.timeout,
            )
        self.base = str(connection.base_url).rstrip("/")
        self.headers = {"Authorization": f"Bearer {connection.key()}"}
        self.name = profile.model_id
        self.timeout = connection.timeout
        self.capabilities = profile.capabilities
        self.rates = profile.rates.rates()
        self.allowed_ids = profile.response_model_ids | {self.name}
        self.token_field = profile.token_field
        self.effort = profile.reasoning_effort
        self.reasoning_reserve = profile.reasoning_reserve
        self.reasoning_modes = (self.effort,) if self.effort else ()

    def output_bound(self, max_tokens):
        return max_tokens + self.reasoning_reserve

    def quality_options(self, max_tokens, options):
        parameters = {self.token_field: self.output_bound(max_tokens)}
        for key in ("temperature", "top_p"):
            if getattr(self.capabilities, key) and options.get(key) is not None:
                parameters[key] = options[key]
        if self.effort:
            parameters["reasoning_effort"] = self.effort
        return parameters

    async def request(self, method, path, **options):
        for attempt in range(2):
            try:
                async with asyncio.timeout(self.timeout):
                    response = await self.http.request(
                        method,
                        self.base + path,
                        headers=self.headers,
                        follow_redirects=False,
                        timeout=self.timeout,
                        **options,
                    )
                if response.status_code == 429:
                    raise ModelRateLimited("rate_limited")
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as error:
                if error.response.status_code >= 500 and attempt == 0:
                    await asyncio.sleep(0.6)
                    continue
                detail = {}
                try:
                    payload = error.response.json()
                    detail = payload.get("error") if isinstance(payload, dict) else {}
                except (ValueError, TypeError):
                    pass
                log.warning(
                    "provider_http_error",
                    extra={
                        "error_type": str(detail.get("type") or "upstream_http")[:80],
                        "http_status": error.response.status_code,
                        "platform_code": str(detail.get("code", ""))[:80],
                        "platform_error_code": str(
                            detail.get("message") or error.response.headers.get("content-type", "")
                        )[:160],
                    },
                )
                raise ModelUnavailable("upstream_request_failed") from None
            except (httpx.TimeoutException, TimeoutError):
                if attempt == 0:
                    await asyncio.sleep(0.6)
                    continue
                raise ModelTimeout("request_timeout") from None
            except httpx.HTTPError as error:
                if attempt == 0:
                    await asyncio.sleep(0.6)
                    continue
                log.warning(
                    "provider_transport_error",
                    extra={
                        "provider": getattr(self, "provider", ""),
                        "error_type": type(error).__name__,
                    },
                )
                raise ModelUnavailable("upstream_request_failed") from None
            except ValueError:
                if attempt == 0:
                    await asyncio.sleep(0.6)
                    continue
                raise ModelUnavailable("upstream_request_failed") from None
        raise ModelUnavailable("upstream_request_failed")

    async def catalog(self):
        if not self.capabilities.model_catalog:
            raise ModelCapabilityError("model_capability_incompatible:model_catalog")
        result = await self.request("GET", "/models")
        if not isinstance(result.get("data"), list):
            raise ModelUnavailable("invalid_model_catalog")
        return tuple(
            self.catalog_entry(identifier, item)
            for item in objects(result["data"])
            if (identifier := actual_id(item.get("id")))
        )

    def catalog_entry(self, identifier, item):
        return CatalogEntry(identifier)

    async def models(self):
        return {
            identifier
            for entry in await self.catalog()
            for identifier in (entry.model_id, *entry.aliases)
        }

    def usage(self, value):
        return normalize_usage(value)

    def visible_content(self, value):
        return value.strip() if isinstance(value, str) else ""

    async def complete(
        self,
        messages,
        *,
        max_tokens,
        temperature=None,
        top_p=None,
        json_mode=False,
        tools=None,
        json_schema=None,
    ):
        options = dict(
            temperature=temperature,
            top_p=top_p,
            json_mode=json_mode,
            tools=tools,
            json_schema=json_schema,
        )
        self.capabilities.validate_request(options, output=self.output_bound(max_tokens))
        parameters = self.quality_options(max_tokens, options)
        if tools:
            parameters["tools"] = tools
        if json_schema is not None:
            parameters["response_format"] = {"type": "json_schema", "json_schema": json_schema}
        elif json_mode:
            parameters["response_format"] = {"type": "json_object"}
        safe_messages = [
            {key: value for key, value in message.items() if key != "name"}
            if isinstance(message, dict)
            else message
            for message in messages
        ]
        result = await self.request(
            "POST",
            "/chat/completions",
            json=dict(model=self.name, messages=safe_messages, **parameters),
        )
        model_id = actual_id(result.get("model"))
        if model_id not in self.allowed_ids:
            log.warning(
                "provider_model_identity",
                extra={"provider": getattr(self, "provider", ""), "actual": str(model_id)[:80]},
            )
            raise ModelUnavailable("unexpected_model_identity")
        self.last_model_id = model_id
        choices = objects(result.get("choices"))
        choice = choices[0] if choices else {}
        message = mapping(choice.get("message"))
        finish = choice.get("finish_reason")
        calls = parse_calls(message) if tools and finish == "tool_calls" else ()
        text = self.visible_content(message.get("content"))
        prompt, output, cached, written, reasoning = self.usage(result.get("usage"))
        if (
            finish not in ("stop", "tool_calls")
            or (finish == "tool_calls" and not calls)
            or not (text or calls)
        ):
            raise EmptyCompletion(
                "truncated_completion" if finish == "length" else "empty_or_invalid_completion",
                prompt,
                output,
                cached_input_tokens=cached,
                cache_write_tokens=written,
                reasoning_tokens=reasoning,
            )
        return Completion(
            text,
            prompt,
            output,
            calls,
            cached_input_tokens=cached,
            cache_write_tokens=written,
            reasoning_tokens=reasoning,
            model_version=model_id,
            finish_reason=finish,
        )
