"""Runtime controls shared by the daily writer and its admin boundary."""

from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DailySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: bool = False
    capture_enabled: bool = True
    auto_enabled: bool = False
    delivery_hours: int = Field(48, ge=1, le=168)
    currency: Literal["USD", "CNY"] = "USD"
    profile: str = Field("kimi", pattern=r"^[a-z][a-z0-9_-]{0,47}$")
    timezone: str = Field("Asia/Shanghai", max_length=80)
    at: str = Field("00:05", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    retention_hours: int = Field(72, ge=24, le=720)
    article_days: int = Field(30, ge=1, le=365)
    catchup_hours: int = Field(24, ge=1, le=24)
    history: int = Field(7, ge=0, le=7)
    part_bytes: int = Field(1300, ge=256, le=4000)
    delivery: bool = False
    channels: frozenset[Literal["qq", "ilink"]] = frozenset()
    per_article: int = Field(0, ge=0, le=10_000_000)
    per_user: int = Field(0, ge=0, le=50_000_000)
    daily_budget: int = Field(0, ge=0, le=500_000_000)
    daily_requests: int = Field(0, ge=0, le=1000)
    concurrency: Literal[1] = 1

    @field_validator("timezone")
    @classmethod
    def validate_zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("请使用有效的 IANA 时区") from None
        return value
