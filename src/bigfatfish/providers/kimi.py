"""K3.1 Pro Chat Completions, with separate provider parameters and billing."""

import hashlib

from pydantic import SecretStr

from ..model import (
    MODEL_ID,
    Completion,
    EmptyCompletion,
    ModelRates,
    ModelUnavailable,
)
from ..settings import KIMI_OFFICIAL, KIMI_STANDARD, Settings
from .config import Capabilities
from .openai import OpenAIChat, actual_id, function_calls

STANDARD_RATES = ModelRates(2_000_000, 10_000_000, 200_000, 2_000_000)


class Kimi(OpenAIChat):
    provider = "kimi"

    def __init__(self, settings: Settings, *, http):
        base = settings.kimi_base_url
        self.official = settings.kimi_api_flavor == "moonshot"
        if settings.kimi_api_key is None or not settings.kimi_api_key.get_secret_value().strip():
            raise ValueError("请在本机私有配置中设置 KIMI_API_KEY")
        native_url = str(base).rstrip("/") == KIMI_OFFICIAL
        if self.official != native_url or (self.official and settings.kimi_model != KIMI_STANDARD):
            raise ValueError("Kimi API 类型、地址和标准版模型 ID 不匹配")
        if base.host == "deepseek.com" or (base.host or "").endswith(".deepseek.com"):
            raise ValueError("Kimi 配置不能使用 DeepSeek API 地址")
        if settings.kimi_api_key == settings.deepseek_api_key:
            raise ValueError("Kimi 与 DeepSeek 需使用各自的凭证")
        self.host = base.host
        self.consent_scope = kimi_consent_scope(str(base).rstrip("/"))
        self.allowed_ids = settings.kimi_response_model_ids | {settings.kimi_model}
        if any(not MODEL_ID.fullmatch(identifier) for identifier in self.allowed_ids):
            raise ValueError("Kimi 返回模型 ID 配置无效")
        if self.official and self.allowed_ids != {KIMI_STANDARD}:
            raise ValueError("官方标准版必须验证 kimi-k3.1-pro")
        self.effort = settings.kimi_reasoning_effort or (
            "low" if self.official else "provider_default"
        )
        if self.official and self.effort == "provider_default":
            raise ValueError("官方 Kimi 请显式配置 low、high 或 max")
        self.reasoning_reserve = settings.kimi_reasoning_reserve
        self.token_field = (
            "max_completion_tokens" if self.official else settings.kimi_compatible_token_field
        )
        self.json_mode = self.official or settings.kimi_compatible_json_mode
        self.tools = self.official or settings.kimi_compatible_tools
        prices = (
            settings.kimi_input_price_micros_per_million,
            settings.kimi_output_price_micros_per_million,
            settings.kimi_cached_input_price_micros_per_million,
            settings.kimi_cache_write_price_micros_per_million,
        )
        if self.official:
            if any(prices) and prices != (2_000_000, 10_000_000, 200_000, 2_000_000):
                raise ValueError("官方标准版使用固定的已核实美元费率")
            self.rates = STANDARD_RATES
        else:
            if not all(prices):
                raise ValueError("兼容供应商须明确配置输入、输出、缓存命中及写入费率")
            self.rates = ModelRates(*prices)
        self.last_model_id = None
        super().__init__(
            settings.kimi_api_key.get_secret_value(),
            str(base),
            settings.kimi_model,
            settings.kimi_timeout,
            http=http,
        )

    def quality_options(self, max_tokens, options):
        return {"reasoning_effort": self.effort, self.token_field: self.output_bound(max_tokens)}

    def output_bound(self, max_tokens: int) -> int:
        return max_tokens + self.reasoning_reserve

    async def complete(
        self,
        messages,
        *,
        max_tokens,
        temperature=None,
        top_p=None,
        json_mode=False,
        tools=None,
    ) -> Completion:
        parameters = {self.token_field: self.output_bound(max_tokens)}
        if tools:
            if not self.tools or any(item.get("type") != "function" for item in tools):
                raise ModelUnavailable("tools_not_supported")
            parameters["tools"] = tools
        if json_mode and self.json_mode:
            parameters["response_format"] = {"type": "json_object"}
        extra = {} if self.effort == "provider_default" else {"reasoning_effort": self.effort}
        result = await self.request(messages, **parameters, extra_body=extra)
        model = actual_id(result.model)
        if model not in self.allowed_ids:
            raise ModelUnavailable("unexpected_model_identity")
        self.last_model_id = model
        choice = result.choices[0] if result.choices else None
        message = choice.message if choice else None
        text = (message.content or "").strip() if message else ""
        finish = choice.finish_reason if choice else None
        calls = function_calls(message) if tools and finish == "tool_calls" else ()
        usage = result.usage
        measured = usage and usage.prompt_tokens > 0 and usage.completion_tokens >= 0
        prompt = usage.prompt_tokens if measured else 0
        output = usage.completion_tokens if measured else 0
        details = usage.prompt_tokens_details if usage else None
        cached = details.cached_tokens if details else None
        written = getattr(details, "cache_write_tokens", None)
        if written is None and details:
            written = (details.model_extra or {}).get("cache_write_tokens")
        if type(cached) is not int or not 0 <= cached <= prompt:
            cached = None
        if type(written) is not int or not 0 <= written <= prompt - (cached or 0):
            written = None
        output_details = usage.completion_tokens_details if usage else None
        reason_count = output_details.reasoning_tokens if output_details else None
        if type(reason_count) is not int or not 0 <= reason_count <= output:
            reason_count = None
        if (
            finish not in {"stop", "tool_calls"}
            or (finish == "tool_calls" and not calls)
            or not (text or calls)
        ):
            raise EmptyCompletion(
                finish or "empty_completion",
                prompt,
                output,
                cached_input_tokens=cached,
                cache_write_tokens=written,
                reasoning_tokens=reason_count,
            )
        reasoning = (message.model_extra or {}).get("reasoning_content") if calls else None
        return Completion(
            text,
            prompt,
            output,
            calls,
            cached_input_tokens=cached,
            model_version=model,
            cache_write_tokens=written,
            reasoning_tokens=reason_count,
            finish_reason=finish,
            tool_reasoning=reasoning if isinstance(reasoning, str) else None,
        )


def build_legacy_kimi(settings, http):
    model = Kimi(settings, http=http)
    model.capabilities = Capabilities(
        json_mode=model.json_mode,
        function_calling=model.tools,
        reasoning=model.official or model.effort != "provider_default",
        cache_usage=True,
        model_catalog=True,
    )
    model.reasoning_modes = ("low", "high", "max") if model.official else ()
    return model


def build_configured_kimi(connection, profile, http):
    official = str(connection.base_url).rstrip("/") == KIMI_OFFICIAL
    rates = profile.rates.rates() if profile.rates else None
    if not official and rates is None:
        raise ValueError("非官方 Kimi 配置须明确填写四项费率")
    if official and rates and rates != STANDARD_RATES:
        raise ValueError("官方标准版使用已核实的固定费率")
    capabilities = profile.capabilities or Capabilities()
    model = build_legacy_kimi(
        Settings(
            _env_file=None,
            model_provider="kimi",
            kimi_api_key=SecretStr(connection.key()),
            kimi_base_url=connection.base_url,
            kimi_model=profile.model_id,
            kimi_response_model_ids=profile.response_model_ids,
            kimi_timeout=connection.timeout,
            kimi_api_flavor="moonshot" if official else "compatible",
            kimi_reasoning_effort=profile.reasoning_effort,
            kimi_reasoning_reserve=profile.reasoning_reserve or 768,
            kimi_compatible_token_field=profile.token_field,
            kimi_compatible_json_mode=capabilities.json_mode,
            kimi_compatible_tools=capabilities.function_calling,
            **(
                dict(
                    kimi_input_price_micros_per_million=rates.input,
                    kimi_output_price_micros_per_million=rates.output,
                    kimi_cached_input_price_micros_per_million=rates.cached,
                    kimi_cache_write_price_micros_per_million=rates.write,
                )
                if rates
                else {}
            ),
        ),
        http,
    )
    return model


def kimi_consent_scope(endpoint):
    return hashlib.sha256(endpoint.encode()).hexdigest()
