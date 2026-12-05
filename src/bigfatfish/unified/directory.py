"""One Core process with separate durable work and identity domains."""

import asyncio
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..budget import GlobalModelBudget
from .service import Channel, CoreService


class ChannelPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    admin_ids: frozenset[str] = frozenset()
    plot_dir: Path | None = None
    max_output_tokens: int | None = Field(None, ge=32, le=8000)
    global_daily_requests: int | None = Field(None, ge=0)
    global_daily_tokens: int | None = Field(None, ge=0)
    global_daily_cost_micros: int | None = Field(None, ge=0)
    user_daily_requests: int | None = Field(None, ge=0)
    user_daily_tokens: int | None = Field(None, ge=0)
    user_per_minute: int | None = Field(None, ge=1, le=120)
    agent_tools_enabled: bool | None = None
    agent_web_enabled: bool | None = None
    agent_rest_enabled: bool | None = None
    agent_rest_daily_cost_micros: int | None = Field(None, ge=0, le=1_000_000)
    agent_network_daily: int | None = Field(None, ge=1, le=1000)
    agent_user_web_daily: int | None = Field(None, ge=1, le=100)
    agent_global_web_daily: int | None = Field(None, ge=1, le=1000)


class Deployment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    qq: Path
    ilink: Path
    qq_policy: ChannelPolicy = Field(default_factory=ChannelPolicy)
    ilink_policy: ChannelPolicy = Field(default_factory=ChannelPolicy)
    limits: tuple[int, int, int]
    release: str = Field("development", pattern=r"^(development|[a-f0-9]{7,40})$")

    @model_validator(mode="after")
    def distinct(self):
        if (
            not self.qq.is_absolute()
            or not self.ilink.is_absolute()
            or self.qq.resolve() == self.ilink.resolve()
            or min(self.limits) < 0
        ):
            raise ValueError("两个渠道需要不同的绝对数据目录，以及非负全局预算")
        return self


METRICS = (
    """CREATE TABLE IF NOT EXISTS d13_model_meter (
           id TEXT PRIMARY KEY, persona TEXT NOT NULL, day TEXT NOT NULL, reserved INTEGER NOT NULL,
           input INTEGER, output INTEGER, estimated INTEGER
       )""",
    "CREATE INDEX IF NOT EXISTS d13_meter_day ON d13_model_meter(day)",
    """CREATE TABLE IF NOT EXISTS d14_model_labels (
           id TEXT PRIMARY KEY REFERENCES d13_model_meter(id) ON DELETE CASCADE,
           provider TEXT NOT NULL, model TEXT NOT NULL, actual_model TEXT, started INTEGER NOT NULL
       )""",
    "CREATE INDEX IF NOT EXISTS d14_model_by_profile ON d14_model_labels(provider,model,started)",
)
QQ_RECOVERY = (
    """CREATE TABLE IF NOT EXISTS d13_qq_routes (
           task_id TEXT PRIMARY KEY REFERENCES inbound_tasks(id) ON DELETE CASCADE,
           account TEXT NOT NULL, sender TEXT NOT NULL, message_id TEXT NOT NULL,
           chunk_bytes INTEGER NOT NULL, max_parts INTEGER NOT NULL
       )""",
    "CREATE INDEX IF NOT EXISTS d13_route_account ON d13_qq_routes(account)",
    """CREATE TRIGGER IF NOT EXISTS d13_remove_qq_routes AFTER UPDATE OF consent,state ON users
       WHEN (OLD.consent=1 AND NEW.consent=0) OR NEW.state='blocked'
       BEGIN
           DELETE FROM d13_qq_routes WHERE task_id IN (
               SELECT id FROM inbound_tasks WHERE user_scope=NEW.id
           );
       END""",
)


class CoreDirectory:
    def __init__(
        self, services: CoreService | dict[Channel, CoreService], *, release="development"
    ) -> None:
        self.isolated = isinstance(services, dict)
        self.services = services if self.isolated else {"qq": services}
        self.primary = self.services.get("qq") or next(iter(self.services.values()))
        self.release = release
        self.model_control = None

    def route(self, channel: Channel) -> CoreService:
        return self.services[channel] if self.isolated else self.primary

    @property
    def accepting(self):
        return all(item.accepting for item in self.services.values())

    async def activate(self, limits: tuple[int, int, int]) -> None:
        primary = self.primary.bot
        stores = tuple(unit.bot.store for unit in self.services.values())
        coordinator = GlobalModelBudget(stores, limits)
        # Both old stores keep their configuration rows for rollback. New writes have one owner.
        for channel, unit in self.services.items():
            bot = unit.bot
            bot.release = self.release
            for sql in METRICS:
                await bot.store._write(sql)
            if channel == "qq":
                for sql in QQ_RECOVERY:
                    await bot.store._write(sql)
                unit.journal.qq_recovery = True
            bot.budget.global_budget = coordinator
            bot.model_slots = primary.model_slots
            bot.agent.model_slots = primary.model_slots
            bot.personas.registry = primary.personas.registry
            bot.personas.controls = primary.store
            bot.personas.lock = primary.personas.lock
            bot.delivery_file = primary.delivery_file
            await bot.load_engine_profiles()

    async def prune(self) -> None:
        await asyncio.gather(*(item.prune(maintain=False) for item in self.services.values()))
        await self.primary.bot.engines.maintain()

    async def close(self) -> None:
        try:
            await asyncio.gather(
                *(item.close(close_engine=False) for item in self.services.values())
            )
        finally:
            await self.primary.bot.engines.close()

    def version_scope(self) -> Literal["dual", "single"]:
        return "dual" if self.isolated else "single"
