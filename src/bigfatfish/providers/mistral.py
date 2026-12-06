"""Official Mistral Chat Completions and account model catalog."""

from .compatible import CompatibleProvider, mapping, objects
from .config import Capabilities, CatalogEntry, Prices
from .openai import actual_id

ORIGIN = "https://api.mistral.ai/v1"
# Official model cards and pricing. Keep moving aliases out of implicit response allowlists.
DEFAULTS = {
    "mistral-large-4-0": (
        frozenset({"mistral-large-4-0", "mistral-large-4"}),
        1_000_000,
        ("low", "medium", "high"),
        "high",
        Prices(input=700_000, output=2_100_000, cached=70_000, write=0),
    ),
    "mistral-small-2603": (
        frozenset({"mistral-small-2603", "mistral-small-4-0-26-03"}),
        256_000,
        ("none", "high"),
        "none",
        Prices(input=150_000, output=600_000, cached=15_000, write=0),
    ),
}


class MistralProvider(CompatibleProvider):
    def __init__(self, connection, profile, http):
        if str(connection.base_url).rstrip("/") != ORIGIN:
            raise ValueError("Mistral 官方适配器仅接受 https://api.mistral.ai/v1")
        if profile.token_field != "max_tokens":
            raise ValueError("Mistral Chat Completions 使用 max_tokens")
        model = next((row for row in DEFAULTS.values() if profile.model_id in row[0]), None)
        if model:
            aliases, window, modes, default, prices = model
            if profile.reasoning_effort and profile.reasoning_effort not in modes:
                raise ValueError("Mistral 模型不支持配置的推理等级")
            supported = Capabilities(
                json_mode=True,
                json_schema=True,
                function_calling=True,
                streaming=True,
                reasoning=True,
                temperature=True,
                top_p=True,
                cache_usage=True,
                model_catalog=True,
                context_window=window,
            )
            profile = profile.model_copy(
                update={
                    "capabilities": profile.capabilities or supported,
                    "rates": profile.rates or prices,
                    "reasoning_effort": profile.reasoning_effort or default,
                    "response_model_ids": profile.response_model_ids | aliases,
                }
            )
        super().__init__(connection, profile, http)
        if model:
            self.reasoning_modes = model[2]

    def catalog_entry(self, identifier, item):
        aliases = item.get("aliases")
        capabilities = mapping(item.get("capabilities"))
        window = item.get("max_context_length")
        chat = capabilities.get("completion_chat")
        return CatalogEntry(
            identifier,
            tuple(alias for alias in aliases if actual_id(alias))
            if isinstance(aliases, list)
            else (),
            tuple(sorted(key for key, enabled in capabilities.items() if enabled is True)),
            window if type(window) is int and window > 0 else None,
            False if item.get("archived") is True else chat if isinstance(chat, bool) else None,
        )

    def usage(self, value):
        prompt, output, cached, _, reasoning = super().usage(value)
        # The official usage schema exposes cached reads and no separate write bucket.
        return prompt, output, cached, None, reasoning

    def visible_content(self, value):
        if isinstance(value, str):
            return value.strip()
        return "".join(
            chunk["text"]
            for chunk in objects(value)
            if chunk.get("type") == "text" and isinstance(chunk.get("text"), str)
        ).strip()
