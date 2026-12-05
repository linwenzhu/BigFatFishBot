from .kimi import Kimi
from .model import DeepSeek


def build_model(settings, http, provider=None):
    provider = provider or settings.model_provider
    if provider == "kimi":
        return Kimi(settings, http=http)
    key = settings.deepseek_api_key
    if not key or not key.get_secret_value().strip():
        raise ValueError("请在权限为 0600 的 .env 中设置 DEEPSEEK_API_KEY")
    return DeepSeek(
        key.get_secret_value(),
        str(settings.deepseek_base_url),
        settings.deepseek_model,
        settings.deepseek_timeout,
        http=http,
    )
