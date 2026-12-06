"""A private, globally selected model profile shared by the two channel services."""

import json
import time
from contextlib import AsyncExitStack
from dataclasses import asdict

from ..files import atomic_write, private_dir
from ..model import ModelUnavailable
from ..model_provider import configured_models, selection


class ModelControl:
    def __init__(self, settings, http, *, registry=None):
        self.settings = settings
        self.path = settings.model_selection_file
        self.entries, default = configured_models(settings, http, registry)
        self.active, self.previous = selection(settings, self.entries, default)
        self.profiles = {self.active: self.entries[self.active].build()}
        self.verified_until = {}
        self.catalogs = {}
        for name, entry in self.entries.items():
            if name != self.active:
                try:
                    self.profiles[name] = entry.build()
                except ValueError:
                    continue

    @property
    def model(self):
        return self.profiles[self.active]

    @property
    def services(self):
        return {
            item.identity.provider_id: (
                item.identity.display_name,
                item.identity.endpoint,
                item.scope,
            )
            for name, item in self.entries.items()
            if item.scope and name in self.profiles
        }

    @staticmethod
    def limits(directory):
        return [
            item.bot.settings.global_daily_cost_micros for item in directory.services.values()
        ] + ([directory.primary.bot.budget.global_budget.limits[2]] if directory.isolated else [])

    def money_ready(self, name, directory):
        model = self.profiles.get(name)
        if model is None:
            return False
        limits = self.limits(directory)
        rates_known = bool(model.rates and model.rates.input > 0 and model.rates.output > 0)
        if self.entries[name].requires_cost_limit:
            return rates_known and all(limits)
        return not any(limits) or rates_known

    def validate_active(self, directory):
        if not self.money_ready(self.active, directory):
            raise ValueError("当前模型须配置有效费率及所需的渠道和统一 Core 金额上限")
        if any(item.bot.settings.sillytavern_url for item in directory.services.values()) and not (
            self.model.rates.input and self.model.rates.output
        ):
            raise ValueError("SillyTavern 真实模型须配置输入与输出单价以限制单轮费用")

    def verified(self, name):
        return self.verified_until.get(name, 0) > time.monotonic()

    async def describe(self, directory):
        rows = []
        for name, entry in self.entries.items():
            model = self.profiles.get(name)
            identity = entry.identity
            rates = model.rates if model else entry.fallback_rates
            observed = []
            usage = dict(
                requests=0,
                input=0,
                output=0,
                estimated_micros=0,
                reserved_micros=0,
                cached=0,
                cache_write=0,
                reasoning=0,
            )
            if model:
                for item in directory.services.values():
                    store = item.bot.store
                    where = (name, identity.provider_id, entry.model_id)
                    totals = (
                        await store._rows(
                            """SELECT count(*),coalesce(sum(input),0),coalesce(sum(output),0),
                                      coalesce(sum(estimated),0),
                                      coalesce(sum(CASE WHEN estimated IS NULL THEN reserved END),0),
                                      coalesce(sum(cached),0),coalesce(sum(cache_write),0),
                                      coalesce(sum(reasoning),0)
                               FROM d13_model_meter JOIN d14_model_labels USING(id)
                               LEFT JOIN d15_model_usage USING(id)
                               WHERE coalesce(profile_id,provider)=? AND provider=? AND model=?
                               AND day=date('now','+8 hours')""",
                            where,
                        )
                    )[0]
                    for field, total in zip(usage, totals, strict=True):
                        usage[field] += total
                    observed.extend(
                        await store._rows(
                            """SELECT started,actual_model FROM d14_model_labels
                               LEFT JOIN d15_model_usage USING(id)
                               WHERE coalesce(profile_id,provider)=? AND provider=? AND model=?
                               AND actual_model IS NOT NULL ORDER BY started DESC LIMIT 1""",
                            where,
                        )
                    )
            rows.append(
                {
                    "provider": identity.provider_id,
                    "provider_id": identity.provider_id,
                    "profile_id": name,
                    "adapter_type": identity.adapter_type,
                    "display_name": identity.display_name,
                    "configured_model": entry.model_id,
                    "actual_model": (model.last_model_id or max(observed, default=(0, None))[1])
                    if model
                    else None,
                    "configured": bool(model),
                    "key_configured": entry.key_configured or bool(model),
                    "timeout": entry.timeout,
                    "capabilities": model.capabilities.model_dump() if model else None,
                    "reasoning_modes": getattr(model, "reasoning_modes", ()),
                    "reasoning_effort": getattr(model, "effort", None),
                    "rates": asdict(rates) if rates else None,
                    "catalog_verified": self.verified(name),
                    "catalog": [asdict(row) for row in self.catalogs.get(name, ())]
                    if self.verified(name)
                    else [],
                    "requires_probe": entry.requires_probe,
                    "budget_ready": self.money_ready(name, directory),
                    "today_usage": usage if model else None,
                }
            )
        return {
            "active": self.active,
            "previous": self.previous,
            "profiles": rows,
            "can_probe": self.settings.model_catalog_probe_enabled,
            "can_switch": bool(self.settings.model_web_switch_enabled and self.path),
        }

    async def probe(self, name):
        if not self.settings.model_catalog_probe_enabled or name not in self.profiles:
            return False
        self.verified_until.pop(name, None)
        self.catalogs.pop(name, None)
        model = self.profiles[name]
        try:
            catalog = await model.catalog()
        except ModelUnavailable:
            return False
        found = any(
            row.accepts_chat is not False and model.name in (row.model_id, *row.aliases)
            for row in catalog
        )
        if found:
            self.catalogs[name] = catalog
            self.verified_until[name] = time.monotonic() + 600
        return found

    async def switch(self, name, directory, *, rollback=False):
        if not (self.settings.model_web_switch_enabled and self.path and name in self.profiles):
            return False
        if name == self.active or (rollback and name != self.previous):
            return False
        if self.entries[name].requires_probe and not self.verified(name) and not rollback:
            return False
        if not self.money_ready(name, directory):
            return False
        async with AsyncExitStack() as stack:
            for item in directory.services.values():
                await stack.enter_async_context(item.gate)
            if name == self.active or (rollback and name != self.previous):
                return False
            if self.entries[name].requires_probe and not self.verified(name) and not rollback:
                return False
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
            atomic_write(
                self.path,
                json.dumps(
                    {
                        "profile_id": name,
                        "previous": self.active,
                        "previous_fingerprint": self.entries[self.active].fingerprint,
                        "fingerprint": self.entries[name].fingerprint,
                    }
                ),
            )
            self.previous, self.active = self.active, name
            for item in directory.services.values():
                item.bot.model = item.bot.budget.model = self.model
        return True
