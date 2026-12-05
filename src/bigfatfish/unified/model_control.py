"""A single validated model selection shared by the two channel services."""

import json
import time
from contextlib import AsyncExitStack
from dataclasses import asdict

from ..files import atomic_write, private_dir, read_private
from ..model import ModelRates, ModelUnavailable
from ..model_provider import build_model

PROVIDERS = ("deepseek", "kimi")


class ModelControl:
    def __init__(self, settings, http):
        self.settings = settings
        self.path = settings.model_selection_file
        self.profiles = {}
        self.verified_until = {}
        self.active = settings.model_provider
        for name in PROVIDERS:
            try:
                self.profiles[name] = build_model(settings, http, name)
            except ValueError:
                continue
        if self.path and not self.path.is_absolute():
            raise ValueError("MODEL_SELECTION_FILE 需要本机绝对路径")
        if self.path and (self.path.exists() or self.path.is_symlink()):
            state = json.loads(read_private(self.path, limit=1024))
            if (
                not isinstance(state, dict)
                or set(state) != {"provider"}
                or state["provider"] not in PROVIDERS
            ):
                raise ValueError("模型选择文件无效")
            self.active = state["provider"]
        if self.active not in self.profiles:
            # Preserve the relevant setup error without starting with a different provider.
            build_model(settings, http, self.active)

    @property
    def model(self):
        return self.profiles[self.active]

    def money_ready(self, name, directory):
        return name != "kimi" or (
            all(
                item.bot.settings.global_daily_cost_micros > 0
                for item in directory.services.values()
            )
            and (not directory.isolated or directory.primary.bot.budget.global_budget.limits[2] > 0)
        )

    def validate_active(self, directory):
        if not self.money_ready(self.active, directory):
            raise ValueError("启用 Kimi 前须设置每个渠道及统一 Core 的已批准模型金额上限")

    async def describe(self, directory):
        rows = []
        for name in PROVIDERS:
            model = self.profiles.get(name)
            key = getattr(self.settings, name + "_api_key")
            if name == "kimi":
                prices = asdict(model.rates) if model else None
                thinking = ["low", "high", "max"] if model and model.official else []
            else:
                prices = asdict(
                    ModelRates(
                        self.settings.input_price_micros_per_million,
                        self.settings.output_price_micros_per_million,
                    )
                )
                thinking = ["disabled"]
            observed = []
            usage = dict(requests=0, input=0, output=0, estimated_micros=0, reserved_micros=0)
            if model and directory.isolated:
                for item in directory.services.values():
                    store = item.bot.store
                    where = (name, model.name)
                    totals = (
                        await store._rows(
                            """SELECT count(*),coalesce(sum(input),0),coalesce(sum(output),0),
                                  coalesce(sum(estimated),0),
                                  coalesce(sum(CASE WHEN estimated IS NULL THEN reserved END),0)
                           FROM d13_model_meter JOIN d14_model_labels USING(id)
                           WHERE provider=? AND model=? AND day=date('now','+8 hours')""",
                            where,
                        )
                    )[0]
                    for field, total in zip(usage, totals, strict=True):
                        usage[field] += total
                    observed.extend(
                        await store._rows(
                            "SELECT started,actual_model FROM d14_model_labels WHERE provider=? AND model=? "
                            "AND actual_model IS NOT NULL ORDER BY started DESC LIMIT 1",
                            where,
                        )
                    )
            rows.append(
                {
                    "provider": name,
                    "configured_model": getattr(self.settings, name + "_model"),
                    "actual_model": (model.last_model_id or max(observed, default=(0, None))[1])
                    if model
                    else None,
                    "configured": bool(model),
                    "key_configured": bool(key and key.get_secret_value().strip()),
                    "timeout": getattr(self.settings, name + "_timeout"),
                    "reasoning_modes": thinking,
                    "reasoning_effort": getattr(
                        model, "effort", "disabled" if name == "deepseek" else None
                    ),
                    "rates": prices,
                    "catalog_verified": self.verified_until.get(name, 0) > time.monotonic(),
                    "budget_ready": self.money_ready(name, directory),
                    "today_usage": usage if directory.isolated else None,
                }
            )
        return {
            "active": self.active,
            "profiles": rows,
            "can_probe": self.settings.model_catalog_probe_enabled,
            "can_switch": bool(self.settings.model_web_switch_enabled and self.path),
        }

    async def probe(self, name):
        if not self.settings.model_catalog_probe_enabled or name not in self.profiles:
            return False
        self.verified_until.pop(name, None)
        model = self.profiles[name]
        try:
            found = model.name in await model.models()
        except ModelUnavailable:
            return False
        if found:
            self.verified_until[name] = time.monotonic() + 600
        return found

    async def switch(self, name, directory):
        if not (self.settings.model_web_switch_enabled and self.path and name in self.profiles):
            return False
        if name == "kimi" and self.verified_until.get(name, 0) <= time.monotonic():
            return False
        if not self.money_ready(name, directory):
            return False
        if name == "deepseek" and any(
            item.bot.settings.global_daily_cost_micros > 0
            and not (
                item.bot.settings.input_price_micros_per_million
                and item.bot.settings.output_price_micros_per_million
            )
            for item in directory.services.values()
        ):
            return False
        async with AsyncExitStack() as stack:
            for item in directory.services.values():
                await stack.enter_async_context(item.gate)
            if any(
                not item.accepting or item.jobs or item.workers
                for item in directory.services.values()
            ):
                return False
            for item in directory.services.values():
                pending = await item.bot.store._rows(
                    "SELECT EXISTS(SELECT 1 FROM inbound_tasks WHERE phase IN ('received','processing')) "
                    "OR EXISTS(SELECT 1 FROM outbound_parts WHERE outcome IN ('ready','sending'))"
                )
                if pending[0][0]:
                    return False
            private_dir(self.path.parent)
            atomic_write(self.path, json.dumps({"provider": name}))
            self.active = name
            for item in directory.services.values():
                item.bot.model = item.bot.budget.model = self.model
        return True
