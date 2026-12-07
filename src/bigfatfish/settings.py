from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, Field, HttpUrl, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REST_PRICE_MICROS = 750  # USD microdollars per successful Search or Fetch request.
KIMI_OFFICIAL = "https://api.moonshot.ai/v1"
KIMI_STANDARD = "kimi-k3.1-pro"
PROFILE_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,47}$"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    data_dir: Path = Path("data")
    admin_ids: frozenset[str] = frozenset()
    model_provider: str = Field("deepseek", pattern=PROFILE_ID_PATTERN)
    model_profiles_file: Path | None = None
    model_web_switch_enabled: bool = False
    daily_writing_production_approved: bool = False
    daily_writing_profiles_file: Path | None = None
    daily_writing_extractor_file: Path | None = None
    daily_writing_fx_usd_per_cny_ppm: int = Field(0, ge=0, le=1_000_000)
    daily_writing_fx_valid_until: AwareDatetime | None = None
    daily_writing_fx_basis: str = Field("", pattern=r"^[a-zA-Z0-9_.:-]{0,64}$")
    model_catalog_probe_enabled: bool = False
    model_selection_file: Path | None = None
    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: HttpUrl = HttpUrl("https://api.deepseek.com")
    deepseek_model: str = "deepseek-flash"
    deepseek_timeout: float = Field(35, gt=0, le=120)
    kimi_api_key: SecretStr | None = None
    kimi_base_url: HttpUrl = HttpUrl(KIMI_OFFICIAL)
    kimi_model: str = Field(KIMI_STANDARD, pattern=r"^[a-zA-Z0-9._:/-]{1,96}$")
    kimi_response_model_ids: frozenset[str] = frozenset()
    kimi_timeout: float = Field(90, gt=0, le=120)
    kimi_api_flavor: Literal["moonshot", "compatible"] = "moonshot"
    kimi_reasoning_effort: Literal["low", "high", "max", "provider_default"] | None = None
    kimi_reasoning_reserve: int = Field(768, ge=0, le=8192)
    kimi_compatible_token_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    kimi_compatible_json_mode: bool = False
    kimi_compatible_tools: bool = False
    kimi_input_price_micros_per_million: int | None = Field(None, gt=0, le=1_000_000_000)
    kimi_cached_input_price_micros_per_million: int | None = Field(None, gt=0, le=1_000_000_000)
    kimi_cache_write_price_micros_per_million: int | None = Field(None, gt=0, le=1_000_000_000)
    kimi_output_price_micros_per_million: int | None = Field(None, gt=0, le=1_000_000_000)
    max_output_tokens: int = Field(1600, ge=32, le=8000)
    persona: str = "你是大肥鱼机器人，一个友善、务实的 AI 助手。默认使用用户的语言回答。"
    persona_dir: Path | None = None
    reply_delivery_file: Path | None = None
    plot_dir: Path | None = None
    persona_test_mode: bool = False
    experimental_director: bool = False
    conversation_engine_by_persona: dict[str, str] = Field(default_factory=dict)
    conversation_turn_requests: int = Field(2, ge=1, le=4)
    conversation_turn_tokens: int = Field(80_000, ge=128, le=1_000_000)
    conversation_turn_cost_micros: int = Field(50_000, ge=1, le=1_000_000)
    agent_turn_total_requests: int = Field(4, ge=1, le=8)
    agent_turn_final_reserved_requests: int = Field(1, ge=0, le=4)
    sillytavern_url: str = ""
    sillytavern_chromium: Path | None = None
    sillytavern_parallel: int = Field(2, ge=1, le=8)
    conversation_engine_timeout: float = Field(0, ge=0, le=300)
    agent_tools_enabled: bool = True
    agent_web_enabled: bool = False
    agent_search_provider: Literal["deepseek_rest", "deepseek_native", "auto"] = "deepseek_native"
    agent_search_fallback: Literal["none", "deepseek_native"] = "none"
    agent_fetch_provider: Literal["local", "deepseek_rest", "auto"] = "local"
    agent_rest_enabled: bool = False
    agent_rest_daily_cost_micros: int = Field(0, ge=0, le=1_000_000)
    agent_remote_fetch_hosts: frozenset[str] = frozenset()
    agent_network_daily: int = Field(200, ge=1, le=1000)
    agent_cache_capacity: int = Field(96, ge=0, le=500)
    agent_session_seconds: int = Field(1800, ge=60, le=3600)
    agent_disabled_tools: frozenset[
        Literal[
            "calculator", "datetime", "memory_search", "persona_knowledge", "web_search", "read_url"
        ]
    ] = frozenset()
    agent_concurrency: int = Field(4, ge=1, le=32)
    agent_tool_calls: int = Field(4, ge=1, le=8)
    agent_model_loops: int = Field(2, ge=0, le=3)
    agent_timeout: float = Field(25, gt=0, le=60)
    agent_runtime: Literal["legacy", "pi"] = "legacy"
    pi_runtime_enabled: bool = False
    pi_worker_command: str = "node"
    pi_worker_script: Path | None = None
    pi_max_concurrent_runs: int = Field(2, ge=1, le=8)
    agent_user_web_daily: int = Field(8, ge=1, le=100)
    agent_global_web_daily: int = Field(100, ge=1, le=1000)
    agent_native_input_reserve: int = Field(64000, ge=8000, le=250000)
    model_concurrency: int = Field(4, ge=1, le=64)
    user_daily_requests: int = Field(160, ge=0, le=100000)
    user_daily_tokens: int = Field(400000, ge=0, le=100_000_000)
    global_daily_requests: int = Field(2500, ge=0, le=1_000_000)
    global_daily_tokens: int = Field(5_000_000, ge=0, le=1_000_000_000)
    global_daily_cost_micros: int = Field(0, ge=0, le=1_000_000_000_000)
    input_price_micros_per_million: int = Field(0, ge=0, le=1_000_000_000_000)
    output_price_micros_per_million: int = Field(0, ge=0, le=1_000_000_000_000)
    user_per_minute: int = Field(8, ge=1, le=120)
    queue_size: int = Field(128, ge=4, le=1024)
    merge_seconds: float = Field(0.65, ge=0, le=3)
    max_input_chars: int = Field(6000, ge=128, le=30000)
    history_turns: int = Field(8, ge=2, le=32)
    context_chars: int = Field(18000, ge=1000, le=100000)
    narrative_interval: int = Field(5, ge=3, le=30)
    compress_after_turns: int = Field(12, ge=2, le=64)
    wecom_corp_id: str = ""
    wecom_secret: SecretStr | None = None
    wecom_callback_token: SecretStr | None = None
    wecom_encoding_aes_key: SecretStr | None = None
    wecom_account_ids: frozenset[str] = frozenset()
    wecom_listen_host: str = "127.0.0.1"
    wecom_listen_port: int = Field(8080, ge=1, le=65535)

    @field_validator("deepseek_base_url", "kimi_base_url")
    @classmethod
    def require_https(cls, value: HttpUrl) -> HttpUrl:
        if (
            value.scheme != "https"
            or value.username
            or value.password
            or value.query
            or value.fragment
        ):
            raise ValueError("模型 API 地址必须使用 HTTPS，且不含登录信息、查询参数或片段")
        return value

    @model_validator(mode="after")
    def cost_rates_required(self):
        if self.agent_turn_final_reserved_requests > self.agent_turn_total_requests:
            raise ValueError("最终回复预留请求数不能超过整轮模型请求上限")
        if self.conversation_engine_by_persona.get("default", "legacy") != "legacy":
            raise ValueError("Default 人格必须使用 Legacy")
        if (
            self.sillytavern_url
            and self.model_provider == "deepseek"
            and not self.model_profiles_file
            and self.deepseek_api_key
            and not (self.input_price_micros_per_million and self.output_price_micros_per_million)
        ):
            raise ValueError("SillyTavern 真实模型必须配置输入与输出单价以限制单轮费用")
        if (
            self.model_provider == "deepseek"
            and not self.model_profiles_file
            and not self.model_selection_file
            and self.global_daily_cost_micros
            and not (self.input_price_micros_per_million and self.output_price_micros_per_million)
        ):
            raise ValueError("启用全局金额限额时必须配置输入和输出价格")
        if self.agent_rest_enabled and (
            not self.deepseek_api_key or self.agent_rest_daily_cost_micros < REST_PRICE_MICROS
        ):
            raise ValueError("启用 DeepSeek REST 需配置 API Key 及每日独立费用上限")
        return self
