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
        attempts = 2 if method == "GET" else 1
        for attempt in range(attempts):
            status = None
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
                status = response.status_code
                if status == 429:
                    raise ModelRateLimited("rate_limited")
                response.raise_for_status()
                result = response.json()
                if not isinstance(result, dict):
                    raise ValueError("invalid_provider_json")
                return result
            except httpx.HTTPStatusError:
                code = (
                    "provider_rejected"
                    if status is not None and 400 <= status < 500
                    else "upstream_request_failed"
                )
                retryable = status is not None and status >= 500
            except (httpx.TimeoutException, TimeoutError):
                code, retryable = "request_timeout", True
            except httpx.HTTPError:
                code, retryable = "upstream_request_failed", True
            except ValueError:
                code, retryable = "invalid_provider_json", True
            if retryable and attempt + 1 < attempts:
                await asyncio.sleep(0.6)
                continue
            log.warning(
                "provider_request_failed", extra={"http_status": status, "error_type": code}
            )
            error = ModelTimeout if code == "request_timeout" else ModelUnavailable
            raise error(code) from None
        raise AssertionError("request attempt loop exhausted")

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
                extra={"error_type": "unexpected_model_identity"},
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
