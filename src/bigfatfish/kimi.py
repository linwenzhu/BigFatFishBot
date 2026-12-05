"""K3.1 Pro Chat Completions, with separate provider parameters and billing."""

import hashlib

from .model import (
    MODEL_ID,
    Completion,
    EmptyCompletion,
    ModelRates,
    ModelUnavailable,
    OpenAIChat,
    actual_id,
    function_calls,
)
from .settings import KIMI_OFFICIAL, KIMI_STANDARD, Settings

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
        self.consent_scope = hashlib.sha256(str(base).rstrip("/").encode()).hexdigest()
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
