"""DeepSeek's legacy Chat Completions adapter and native search transport."""

from openai.types.chat import ChatCompletionMessageParam
from pydantic import SecretStr

from ..model import Completion, EmptyCompletion, ModelRates, ModelUnavailable
from ..settings import Settings
from .config import Capabilities, endpoint_scope
from .openai import OpenAIChat, actual_id, function_calls


class DeepSeek(OpenAIChat):
    provider = "deepseek"
    last_model_id: str | None = None
    allowed_ids: frozenset[str] = frozenset()

    async def complete(
        self,
        messages: list[ChatCompletionMessageParam],
        *,
        max_tokens: int,
        temperature: float | None = None,
        top_p: float | None = None,
        json_mode: bool = False,
        tools: list[dict] | None = None,
    ) -> Completion:
        parameters = {"response_format": {"type": "json_object"}} if json_mode else {}
        if tools:
            parameters["tools"] = tools
        if temperature is not None:
            parameters["temperature"] = temperature
        if top_p is not None:
            parameters["top_p"] = top_p
        result = await self.request(
            messages,
            max_tokens=max_tokens,
            extra_body={"thinking": {"type": "disabled"}},
            **parameters,
        )
        model_id = actual_id(result.model)
        if self.allowed_ids and model_id not in self.allowed_ids:
            raise ModelUnavailable("unexpected_model_identity")
        message = result.choices[0].message if result.choices else None
        text = (message.content or "").strip() if message else ""
        calls = function_calls(message)
        raw_web = (message.model_extra or {}).get("server_tool_calls", []) if message else []
        steps = (
            tuple(step for step in raw_web[:8] if isinstance(step, dict))
            if isinstance(raw_web, list)
            else ()
        )
        usage = result.usage
        if not text and not calls and not steps:
            raise EmptyCompletion(
                "empty_completion",
                usage.prompt_tokens if usage else 0,
                usage.completion_tokens if usage else 0,
            )
        cache = None
        if usage:
            cache = (usage.model_extra or {}).get("prompt_cache_hit_tokens")
            if cache is None and usage.prompt_tokens_details:
                cache = usage.prompt_tokens_details.cached_tokens
        self.last_model_id = model_id
        return Completion(
            text,
            usage.prompt_tokens if usage else 0,
            usage.completion_tokens if usage else 0,
            calls,
            steps,
            cache if type(cache) is int and 0 <= cache <= usage.prompt_tokens else None,
            self.last_model_id,
        )


def legacy_model(settings, http):
    key = settings.deepseek_api_key
    if not key or not key.get_secret_value().strip():
        raise ValueError("请在权限为 0600 的 .env 中设置 DEEPSEEK_API_KEY")
    model = DeepSeek(
        key.get_secret_value(),
        str(settings.deepseek_base_url),
        settings.deepseek_model,
        settings.deepseek_timeout,
        http=http,
    )
    model.rates = ModelRates(
        settings.input_price_micros_per_million, settings.output_price_micros_per_million
    )
    return model


def native_search_model(settings, http):
    """The operator's independent public-query transport, unrelated to active chat profiles."""
    if not settings.agent_web_enabled or settings.deepseek_base_url.host != "api.deepseek.com":
        return None
    try:
        return legacy_model(settings, http)
    except ValueError:
        return None


def build_legacy_deepseek(settings, http):
    model = legacy_model(settings, http)
    model.capabilities = Capabilities(
        json_mode=True,
        function_calling=True,
        temperature=True,
        top_p=True,
        cache_usage=True,
        model_catalog=True,
        native_web_search=settings.deepseek_base_url.host == "api.deepseek.com",
    )
    model.reasoning_modes = ("disabled",)
    model.effort = "disabled"
    return model


def build_configured_deepseek(connection, profile, http):
    if profile.rates is None:
        raise ValueError("DeepSeek 私有配置须显式填写费率")
    if profile.token_field != "max_tokens" or profile.reasoning_effort or profile.reasoning_reserve:
        raise ValueError("DeepSeek 适配器沿用禁用思考及 max_tokens 的生成协议")
    model = build_legacy_deepseek(
        Settings(
            _env_file=None,
            deepseek_api_key=SecretStr(connection.key()),
            deepseek_base_url=connection.base_url,
            deepseek_model=profile.model_id,
            deepseek_timeout=connection.timeout,
        ),
        http,
    )
    model.capabilities = profile.capabilities or model.capabilities
    model.rates = profile.rates.rates()
    model.allowed_ids = profile.response_model_ids | {profile.model_id}
    return model


def deepseek_consent_scope(endpoint):
    if endpoint in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
        return None
    return endpoint_scope("deepseek", endpoint)
