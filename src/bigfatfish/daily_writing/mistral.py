"""AIHubMix Mistral transport scoped to the isolated daily writer."""

import httpx

from ..model import Completion, ModelRates, ModelUnavailable
from ..providers.compatible import normalize_usage
from .contracts import Rejected
from .writer import VISIBLE_TOKENS

MISTRAL_PROFILE = "mistral-large-4"
MISTRAL_MODEL = "mistral-large-4-0"
MISTRAL_ENDPOINT = "https://aihubmix.com/v1"
MISTRAL_RATES = ModelRates(1_360_000, 4_180_000, 139_900, 1_360_000)
MISTRAL_RESERVE = 8192
# Conservative bookkeeping conversion for a CNY budget. AIHubMix invoices in USD.
CNY_PER_USD = 8


class MistralWriting:
    def __init__(self, http, key, timeout):
        self.http, self.key, self.timeout = http, key, timeout
        self.writing_authorize = None

    async def complete(self, messages, *, max_tokens, json_mode):
        if not json_mode:
            raise Rejected("model_contract_unverified")
        try:
            response = await self.http.post(
                MISTRAL_ENDPOINT + "/chat/completions",
                headers={"Authorization": f"Bearer {self.key}"},
                timeout=self.timeout,
                json={
                    "model": MISTRAL_MODEL,
                    "messages": messages,
                    "max_tokens": max_tokens + MISTRAL_RESERVE,
                    "reasoning_effort": "low",
                    "response_format": {"type": "json_object"},
                    "stream": False,
                },
            )
            response.raise_for_status()
            return self.result(response)
        except Rejected:
            raise
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
            raise ModelUnavailable("writing_mistral_response_unavailable") from None

    @staticmethod
    def result(response):
        if any(
            response.headers.get(name, "").lower() not in ("", "false", "0")
            for name in ("x-aihubmix-fallback", "x-json-repaired")
        ):
            raise Rejected("gateway_modified_response")
        data = response.json()
        identity = response.headers.get("x-aihubmix-model", data.get("model"))
        if identity != MISTRAL_MODEL:
            raise Rejected("unexpected_model_identity")
        (choice,) = data["choices"]
        message = choice["message"]
        if message.get("tool_calls") or message.get("function_call"):
            raise Rejected("unexpected_completion")
        tokens_in, tokens_out, cached, written, reasoning = normalize_usage(data["usage"])
        if (
            not tokens_in
            or not tokens_out
            or data["usage"].get("total_tokens", tokens_in + tokens_out) != tokens_in + tokens_out
        ):
            raise Rejected("invalid_usage")
        finish = choice["finish_reason"]
        content = message.get("content")
        if finish == "stop" and isinstance(content, list):
            content = "".join(chunk["text"] for chunk in content if chunk.get("type") == "text")
        if finish == "stop" and tokens_out - (reasoning or 0) > VISIBLE_TOKENS:
            # Keep usage available to the runtime so this request is settled.
            finish = "length"
        return Completion(
            content if finish == "stop" and isinstance(content, str) else "",
            tokens_in,
            tokens_out,
            cached_input_tokens=cached,
            cache_write_tokens=written,
            reasoning_tokens=reasoning,
            model_version=MISTRAL_MODEL,
            finish_reason=finish,
        )
