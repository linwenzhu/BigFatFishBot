"""Core-owned daily writing workflow and its user authorization boundary."""

import asyncio
import logging
from datetime import date, datetime, time, timedelta
from secrets import compare_digest, token_hex
from time import time as timestamp
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from ..budget import BUSINESS_TZ
from ..messages import split_text
from ..model import ModelUnavailable
from .contracts import Rejected
from .delivery import Outbox
from .literary import LiteraryMaterialExtractor
from .material import bundle_hash, prepare_day
from .mistral import MISTRAL_PROFILE
from .pipeline import execute_pipeline
from .planning import auto_control, due_at, preflight
from .provider import WritingProvider
from .skill import NARRATION, W5_VERSION, WRITING_VERSION, digest
from .stages import StageLedger
from .storage import ROLE, DailyStore, guard, mark_once, provider_binding, row, window
from .writer import VISIBLE_TOKENS, diagnose, parse_article

log = logging.getLogger(__name__)
HELP = (
    "/daily-writing status 查看状态\n/daily-writing on 查看创作授权\n"
    "/daily-writing model 查看默认模型授权\n/daily-writing model mistral 授权 Mistral 手动创作\n"
    "/daily-writing delivery on|off 管理自动发送授权\n"
    "/daily-writing manual on|off 管理手动投递授权\n/daily-writing review on|off 管理后台读稿授权\n"
    "/daily-writing retention <小时> <天> 变更留存许可\n/daily-writing capture pause|resume 管理采集\n"
    "/daily-writing pov [third|first|second|free] 查看或设置叙事人称\n"
    "/daily-writing processing <memory|literary|extract> [作者档案|off] 管理素材处理授权\n"
    "/daily-writing off 撤回并删除创作数据\n"
    "/daily-writing list [页码]\n/daily-writing read <编号> [页码]\n/daily-writing delete <编号>"
)


def positive_page(text):
    return int(text) if text.isascii() and text.isdecimal() and len(text) <= 3 and int(text) else 1


class DailyChannel:
    def __init__(self, runtime, service):
        self.runtime, self.bot = runtime, service.bot
        self.storage = DailyStore(self.bot.store)

    async def capture_profile(self):
        revision, config = await self.runtime.control.config()
        if not (config.enabled and config.capture_enabled and self.runtime.provider.approved):
            return None
        try:
            async with self.runtime.provider.open(config) as (profile, _):
                if profile.currency == config.currency and not getattr(
                    profile, "manual_only", False
                ):
                    return revision, config, profile.key
        except (Rejected, OSError, ValueError, ModelUnavailable):
            pass
        return None

    async def capture_args(self, message, role):
        state = await self.capture_profile() if role.id == ROLE else None
        if not state:
            return None
        revision, config, key = state
        return dict(
            account=message.account,
            peer=message.sender,
            version=role.version,
            retention=config.retention_hours * 3600,
            now=self.runtime.clock(),
            revision=revision,
            profile_key=key,
        )

    async def receipt_args(self):
        state = await self.capture_profile()
        if state:
            _, config, key = state
            return self.runtime.clock(), config.retention_hours * 3600, key
        return None

    async def permitted(self, scope, version=None):
        role = self.bot.personas.registry.get(ROLE)
        if role and (version is None or role.version == version):
            if await self.bot.personas.permitted(scope, role):
                return role
        return None

    async def subscription(self, scope):
        rows = await self.bot.store._rows(
            """SELECT channel,account,peer,profile_key,since,model_since,revision,timezone,
                      pending_timezone,timezone_after,delivery
               FROM dw_subscriptions WHERE scope=?""",
            (scope,),
        )
        return rows[0] if rows else None

    async def command(self, message, argument):
        fields = argument.split()
        operation = fields[0] if fields else "status"
        scope = message.user
        now = self.runtime.clock()
        subscription = await self.subscription(scope)
        if fields in (["off"], ["model", "off"]):
            await self.storage.disable(scope)
            return "已撤回创作授权并清理本地作品和待发任务。已发出的外部请求或消息无法保证撤回。"
        if fields == ["model", "mistral", "off"]:
            if subscription:
                self.runtime.challenges.pop((scope, f"mistral:{subscription[6]}"), None)
            await self.storage.retract_provider(scope, MISTRAL_PROFILE)
            return "已撤回 Mistral 创作授权。已发出的外部请求无法保证撤回。"
        if fields == ["delivery", "off"] and subscription:
            await self.storage.delivery(scope, False, now)
            await auto_control(self, scope, False)
            return "已撤回自动发送授权。"
        if fields in (["manual", "off"], ["review", "off"]):
            await self.storage.retract(scope, fields[0])
            return "已撤回授权。"
        if subscription and fields in (["capture", "pause"], ["capture", "resume"]):
            await self.storage.pause_capture(scope, fields[1] == "pause", now)
            return "已更新采集状态。"
        state, consent = await self.bot.store.user(scope)
        if state != "allowed" or not consent or not await self.permitted(scope):
            return "需要有效的聊天授权和 VERA 角色权限。"
        if operation == "pov":
            if not subscription:
                return "请先开启每日文学创作。"
            return await self.narration_preference(scope, subscription[6], fields)
        _, config = await self.runtime.control.config()
        if operation == "status":
            status = (
                "未订阅"
                if not subscription
                else ("本地创作已同意，待模型授权" if subscription[5] is None else "已授权创作")
            )
            if subscription and subscription[-1]:
                status += "，自动发送已同意"
            return f"每日文学创作 · {status}。\n{HELP}"
        if operation in {"processing", "confirm-processing"}:
            return await self.processing_consent(scope, fields, subscription, config, now)
        if operation in {"list", "read", "delete"}:
            return await self.collection(scope, fields, now, message.chunk_bytes)
        if not config.enabled or not self.runtime.provider.approved:
            return "每日文学创作暂未开放。"
        if fields == ["model", "mistral"] or (
            len(fields) == 3 and fields[:2] == ["confirm-model", "mistral"]
        ):
            return await self.mistral_consent(scope, fields, subscription, config, now)
        if subscription:
            reply = await self.extra_consents(scope, fields, subscription, config, now)
            if reply is not None:
                return reply
        if fields == ["delivery", "on"]:
            if not subscription or subscription[5] is None:
                return "当前渠道无法开启自动发送。可在文集中取稿。"
            await self.storage.delivery(scope, True, now)
            return "已同意每日作品通过本账号私聊自动发送。"
        try:
            async with self.runtime.provider.open(config) as (profile, _):
                if fields == ["on"]:
                    challenge = self.runtime.challenge(scope, "local", profile.key)
                    return (
                        f"每天使用授权期间与 VERA 的私聊创作文学作品。原始素材最多保留 "
                        f"{min(72, config.retention_hours)} 小时，作品最多保留 {min(30, config.article_days)} 天。"
                        f"通过 /daily-writing off 撤回。确认请发 /daily-writing confirm {challenge}。"
                    )
                if operation == "confirm" and len(fields) == 2:
                    if not self.runtime.confirm(scope, "local", profile.key, fields[1]):
                        return "确认码已失效，请重新使用 /daily-writing on。"
                    if subscription and subscription[3] != profile.key:
                        return "模型配置已更换，请先用 /daily-writing off 撤回旧配置。"
                    await self.storage.subscribe(
                        message, profile.scope, profile.key, config.timezone, now
                    )
                    return "已同意每日文学创作。请使用 /daily-writing model 单独确认模型处理授权。"
                if fields == ["model"] and subscription and subscription[3] == profile.key:
                    challenge = self.runtime.challenge(scope, "model", profile.key)
                    return (
                        f"每日文学创作将向 {profile.endpoint} 的 {profile.model_id} "
                        "传输授权后的历史或当日对话及写作所需的人物、关系资料。可用于指定日期手动创作和经另行授权的定时创作。"
                        "可通过 /daily-writing model off 撤回并删除创作数据。"
                        f"确认请发 /daily-writing confirm-model {challenge}。"
                    )
                if operation == "confirm-model" and len(fields) == 2 and subscription:
                    if self.runtime.confirm(scope, "model", profile.key, fields[1]):
                        await self.bot.store._write(
                            """UPDATE dw_subscriptions SET model_since=CASE WHEN model_policy<4
                                   THEN ? ELSE coalesce(model_since,?) END,model_policy=4
                               WHERE scope=? AND revision=? AND profile_key=?""",
                            (now, now, scope, subscription[6], profile.key),
                        )
                        return "已同意该模型处理每日文学创作素材，将从授权后开始留存。"
                    return "确认码已失效，请重新使用 /daily-writing model。"
        except (Rejected, ValueError, ModelUnavailable):
            return "创作模型当前不可用。"
        return HELP

    async def narration_preference(self, scope, revision, fields):
        store = self.bot.store
        if len(fields) == 1:
            current = await store._rows(
                "SELECT narration FROM dw_subscriptions WHERE scope=? AND revision=?",
                (scope, revision),
            )
            if not current:
                return "创作授权已变化。"
            label = NARRATION[current[0][0]][0]
            return (
                f"当前叙事偏好为{label}。\n"
                "third 第三人称限知 · first 第一人称 · second 第二人称 · free 自由选择"
            )
        if len(fields) != 2 or fields[1] not in NARRATION:
            return "可用选项为 third、first、second 或 free。"
        selected = fields[1]
        changed = await store._write(
            """UPDATE dw_subscriptions SET narration=? WHERE scope=? AND revision=?
               AND EXISTS(SELECT 1 FROM users WHERE id=? AND state='allowed' AND consent=1)""",
            (selected, scope, revision, scope),
        )
        if not changed:
            return "创作授权已变化。"
        return f"已将之后新安排的作品设为{NARRATION[selected][0]}。"

    async def processing_consent(self, scope, fields, subscription, config, now):
        if not subscription or subscription[5] is None:
            return "请先完成每日创作订阅及默认模型授权。"
        if len(fields) not in (2, 3, 4) or fields[1] not in {"memory", "literary", "extract"}:
            return HELP
        purpose = fields[1]
        store = self.bot.store
        if fields[0] == "processing" and len(fields) == 3 and fields[2] == "off":
            await store._write(
                "DELETE FROM dw_processing_grants WHERE scope=? AND purpose=?", (scope, purpose)
            )
            return "已撤回该用途的新增处理授权。"
        if not config.enabled or not self.runtime.provider.approved:
            return "每日文学创作暂未开放。"
        consent = subscription[6]

        async def decide(profile):
            challenge_kind = f"processing:{consent}:{purpose}:{profile.name}"
            if fields[0] == "processing":
                code = self.runtime.challenge(scope, challenge_kind, profile.key)
                material = {
                    "memory": "所选日期有来源的记忆",
                    "literary": "提炼的文学素材和必要的合规背景记忆",
                    "extract": "所选日期获准的聊天以提炼文学素材",
                }[purpose]
                return (
                    f"允许 {profile.endpoint} 的 {profile.model_id} 处理{material}。"
                    "包括明确获准用于写作、仍在留存期内的历史日期。此用途可单独撤回。"
                    f"确认请发送 /daily-writing confirm-processing {purpose} {profile.name} {code}。"
                )
            if not self.runtime.confirm(scope, challenge_kind, profile.key, fields[3]):
                return "确认码已失效，请重新申请此处理用途。"
            changed = await store._write(
                """INSERT INTO dw_processing_grants
                   SELECT s.scope,?,?,?,?,?,? FROM dw_subscriptions s JOIN users u ON u.id=s.scope
                   WHERE s.scope=? AND s.revision=? AND s.model_policy=4 AND u.consent=1 AND u.state='allowed'
                   ON CONFLICT(scope,purpose,profile) DO UPDATE SET profile_key=excluded.profile_key,
                       consent=excluded.consent,grant_id=excluded.grant_id,granted=excluded.granted""",
                (purpose, profile.name, profile.key, consent, uuid4().hex, now, scope, consent),
            )
            return "已确认该用途的处理授权。" if changed else "授权状态已变化。"

        if (fields[0] == "processing" and len(fields) > 3) or (
            fields[0] == "confirm-processing" and len(fields) != 4
        ):
            return HELP
        name = fields[2] if len(fields) >= 3 else config.profile
        try:
            if purpose == "extract":
                async with self.runtime.extractor.open() as (profile, _):
                    return (
                        await decide(profile) if len(fields) == 2 or name == profile.name else HELP
                    )
            selection = config.model_copy(update={"profile": name})
            async with self.runtime.provider.open(selection) as (profile, _):
                async with store.lock:
                    binding = await provider_binding(store.db, scope, profile)
                return await decide(profile) if binding else "请先确认该模型的写作授权。"
        except (OSError, ModelUnavailable, ValueError):
            return "该用途的模型配置目前不可用。"

    async def mistral_consent(self, scope, fields, subscription, config, now):
        if not subscription or subscription[5] is None:
            return "请先完成每日创作订阅及默认模型授权。"
        consent = subscription[6]
        kind = f"mistral:{consent}"
        try:
            selected = config.model_copy(update={"profile": MISTRAL_PROFILE})
            async with self.runtime.provider.open(selected) as (profile, _):
                if not getattr(profile, "manual_only", False):
                    raise Rejected("model_contract_unverified")
                if fields == ["model", "mistral"]:
                    code = self.runtime.challenge(scope, kind, profile.key)
                    return (
                        "管理员手动选择 Mistral Large 4 时，会通过 AIHubMix（aihubmix.com）"
                        "把本账号已授权并保留的指定日期对话（包括已获授权导入的历史素材）、"
                        "相关人物及关系资料和必要的文集上下文交给 Mistral 处理。"
                        "此许可适用于手动创作。撤回请发 /daily-writing model mistral off。"
                        f"确认请发 /daily-writing confirm-model mistral {code}。"
                    )
                if not self.runtime.confirm(scope, kind, profile.key, fields[2]):
                    return "确认码已失效，请重新使用 /daily-writing model mistral。"
                granted = await self.storage.grant_provider(
                    scope, consent, profile.name, profile.key, now
                )
                return "已同意 Mistral 手动创作。" if granted else "授权状态未变化。"
        except (OSError, ValueError, ModelUnavailable):
            return "Mistral 创作模型当前不可用。"

    async def extra_consents(self, scope, fields, subscription, config, now):
        if not fields:
            return None
        op = fields[0]
        labels = {
            "manual": "允许管理员为本账号手动推送已生成的某日文学作品。此许可独立于自动发送。",
            "review": "允许本机管理员阅读本账号授权范围内的作品全文。随时可撤回。",
        }
        key = subscription[6]
        if len(fields) == 2 and fields[1] == "on" and op in labels:
            code = self.runtime.challenge(scope, op, key)
            return labels[op] + f" 确认请发 /daily-writing confirm-{op} {code}。"
        if len(fields) == 2 and op in {"confirm-manual", "confirm-review"}:
            kind = op.removeprefix("confirm-")
            if self.runtime.confirm(scope, kind, key, fields[1]):
                await self.storage.grant_extra(scope, key, kind, now)
                return "已记录授权。"
            return "确认码无效。"
        if op in {"retention", "confirm-retention"} and len(fields) in {3, 4}:
            try:
                hours, days = map(int, fields[1:3])
            except ValueError:
                return "留存期限格式无效。"
            if not 24 <= hours <= config.retention_hours or not 1 <= days <= config.article_days:
                return "期限超出当前运营配置。"
            purpose = f"retention:{hours}:{days}"
            if op == "retention" and len(fields) == 3:
                code = self.runtime.challenge(scope, purpose, key)
                return (
                    f"今后获授权的新素材最多保留 {hours} 小时，未来作品最多保留 {days} 天。"
                    f"确认请发 /daily-writing confirm-retention {hours} {days} {code}。"
                )
            if len(fields) == 4 and self.runtime.confirm(scope, purpose, key, fields[3]):
                await self.storage.retention(scope, key, hours, days, now)
                return "已更新期限。"
            return "确认码无效。"
        return None

    async def collection(self, scope, fields, now, limit):
        store = self.bot.store
        action = fields[0]
        if action == "list" and len(fields) <= 2:
            page = positive_page(fields[1]) if len(fields) == 2 else 1
            rows = await store._rows(
                """SELECT a.id,j.day,a.title FROM dw_articles a JOIN dw_jobs j ON a.id=j.id
                   WHERE j.scope=? AND a.expires>? ORDER BY j.end DESC LIMIT 5 OFFSET ?""",
                (scope, now, (page - 1) * 5),
            )
            return (
                "\n".join(f"{key} {day} 《{title}》" for key, day, title in rows)
                or "此页暂无作品。"
            )
        if len(fields) not in (2, 3) or len(fields[1]) != 24:
            return HELP
        key = fields[1]
        if action == "delete":
            if len(fields) != 3 or fields[2] != "确认":
                return f"确定删除请发 /daily-writing delete {key} 确认"
            async with store.transaction():
                db = store.db
                await db.execute(
                    """DELETE FROM dw_articles WHERE id=?
                       AND id IN (SELECT id FROM dw_jobs WHERE scope=?)""",
                    (key, scope),
                )
                await db.execute(
                    """UPDATE dw_jobs SET status='cancelled',reason='user_deleted'
                       WHERE id=? AND scope=? AND status IN ('generated','delivery_pending',
                            'delivering','delivered','partial')""",
                    (key, scope),
                )
            return "已处理删除请求。"
        rows = await store._rows(
            """SELECT a.title,a.body FROM dw_articles a JOIN dw_jobs j ON a.id=j.id
               WHERE j.scope=? AND a.id=? AND a.expires>?""",
            (scope, key, now),
        )
        if not rows:
            return "没有找到该作品。"
        title, body = rows[0]
        pages = split_text(body, max(16, limit - 120), 600, preserve_capacity=True)
        page = positive_page(fields[2]) if len(fields) == 3 else 1
        if page > len(pages):
            return "页码超出范围。"
        return f"【文学创作】《{title}》 {page}/{len(pages)}\n{pages[page - 1]}"


class DailyRuntime:
    def __init__(self, directory, *, provider=None, extractor=None, clock=timestamp):
        self.directory, self.clock = directory, clock
        self.provider = provider or WritingProvider(directory.primary.bot.settings)
        self.control = DailyStore(directory.primary.bot.store)
        self.extractor = extractor or LiteraryMaterialExtractor(
            WritingProvider(directory.primary.bot.settings)
        )
        self.stage_ledger = StageLedger(self)
        self.lock = asyncio.Lock()
        self.challenges = {}
        self.channels = {}
        for key, service in directory.services.items():
            channel = self.channels[key] = DailyChannel(self, service)
            service.daily = service.bot.daily = channel
        self.outboxes = {kind: Outbox(self, kind) for kind in ("qq", "ilink")}
        self.outbox = self.outboxes["qq"]

    def challenge(self, scope, kind, profile):
        now = self.clock()
        self.challenges = {key: value for key, value in self.challenges.items() if value[2] > now}
        code = token_hex(4)
        self.challenges[scope, kind] = (code, profile, now + 300)
        return code

    def confirm(self, scope, kind, profile, code):
        expected = self.challenges.pop((scope, kind), None)
        return bool(
            expected
            and expected[1] == profile
            and expected[2] >= self.clock()
            and code.isascii()
            and compare_digest(expected[0], code)
        )

    async def revision(self):
        return (await self.control.config())[0]

    async def maintain(self):
        for channel in self.channels.values():
            await channel.storage.maintain(self.clock())

    async def maintain_literary_roles(self):
        for channel in self.channels.values():
            store = channel.bot.store
            for scope, version in await store._rows(
                "SELECT DISTINCT scope,persona_version FROM dw_literary_materials"
            ):
                if not await channel.permitted(scope, version):
                    await store._write(
                        "DELETE FROM dw_literary_materials WHERE scope=? AND persona_version=?",
                        (scope, version),
                    )

    async def recover_reservations(self):
        # A reservation has no permission to leave the process until a channel
        # has persisted the matching attempt on the job.
        central = self.control.store
        attempts = await central._rows(
            """SELECT attempt FROM dw_usage WHERE stage='legacy' AND blocked=1 AND actual IS NULL AND created<?""",
            (self.clock() - 180,),
        )
        for (attempt,) in attempts:
            retained = False
            for channel in self.channels.values():
                if await channel.bot.store._rows(
                    "SELECT 1 FROM dw_jobs WHERE attempt=?", (attempt,)
                ):
                    retained = True
                    break
            # Once a job was deleted on withdrawal, its fee is still possible.
            # Only release rows explicitly recorded as never having armed a job.
            if not retained and await central._rows(
                "SELECT 1 FROM dw_usage WHERE attempt=? AND system_reserved IS NULL",
                (attempt,),
            ):
                await central._write(
                    "DELETE FROM dw_usage WHERE attempt=? AND actual IS NULL", (attempt,)
                )

    async def tick(self):
        await self.maintain()
        await self.recover_reservations()
        async with self.lock:
            await self.stage_ledger.recover()
            await self.maintain_literary_roles()
        for outbox in self.outboxes.values():
            await outbox.maintain()
        _, config = await self.control.config()
        if not (config.enabled and self.provider.approved and self.directory.accepting):
            return
        for channel in self.channels.values():
            scopes = await channel.bot.store._rows(
                "SELECT scope FROM dw_subscriptions WHERE model_since IS NOT NULL ORDER BY scope"
            )
            for (scope,) in scopes:
                if not self.directory.accepting:
                    return
                if not await self.resume_pending(channel, scope):
                    await self.schedule(channel, scope)

    async def resume_pending(self, channel, scope):
        async with self.lock:
            revision, config = await self.control.config()
            if not (config.enabled and self.provider.approved and self.directory.accepting):
                return False
            sub = await channel.subscription(scope)
            if not sub or sub[5] is None:
                return False
            pending = await channel.bot.store._rows(
                "SELECT id,day,zone,trigger FROM dw_jobs WHERE scope=? AND status='pending' ORDER BY end DESC LIMIT 1",
                (scope,),
            )
            if not pending:
                return False
            key, stamp, zone, trigger = pending[0]
            if trigger == "manual":
                await self.generate(channel, key, revision, config, sub)
                return True
            if not await self.auto_allowed(channel, scope, config):
                await self.finish(channel, key, "cancelled", "auto_disabled")
                return False
            now = self.clock()
            today = datetime.fromtimestamp(now, ZoneInfo(zone)).date()
            due = datetime.combine(today, time.fromisoformat(config.at), ZoneInfo(zone)).timestamp()
            if stamp == str(today - timedelta(days=1)) and now < due + config.catchup_hours * 3600:
                await self.generate(channel, key, revision, config, sub)
                return True
            await self.finish(channel, key, "skipped", "catchup_expired")
            return False

    async def serve(self):
        while True:
            try:
                await self.tick()
            except Exception as error:
                log.warning("daily_writing_tick_failed", extra={"error_type": type(error).__name__})
            await asyncio.sleep(15)

    async def auto_allowed(self, channel, scope, config, due=None):
        if not config.auto_enabled or not config.delivery:
            return False
        rows = await channel.bot.store._rows(
            """SELECT auto_due,channel FROM dw_subscriptions
               WHERE scope=? AND delivery=1 AND model_since IS NOT NULL AND model_policy=4 AND auto_due IS NOT NULL""",
            (scope,),
        )
        return bool(
            rows
            and rows[0][0] <= (self.clock() if due is None else due)
            and rows[0][1] in config.channels
        )

    async def schedule(self, channel, scope, *, manual=False, execute=True):
        async with self.lock:
            revision, config = await self.control.config()
            if not (config.enabled and self.provider.approved and self.directory.accepting):
                return None
            sub = await channel.subscription(scope)
            role = await channel.permitted(scope)
            if not sub or sub[5] is None or not role:
                return None
            now = self.clock()
            day, zone, start, end, reason = await self.target(
                channel, scope, sub, config, now, manual
            )
            if not manual and not await self.auto_allowed(
                channel, scope, config, due_at(now, zone, config.at)
            ):
                return None
            if reason == "not_due" or max(sub[4], sub[5]) >= end:
                return None
            generation = await channel.bot.store.generation(scope)
            key = digest(f"{scope}:{day}".encode())[:24]
            store = channel.bot.store
            async with store.transaction():
                db = store.db
                if not await guard(db, scope, generation, sub[6]):
                    return None
                overlapping = await row(
                    db,
                    "SELECT id,status FROM dw_jobs WHERE scope=? AND (day=? OR (start<? AND end>?))",
                    (scope, str(day), end, start),
                )
                if overlapping:
                    key, status = overlapping
                    if status != "pending":
                        if not manual and status == "generated":
                            await store.db.execute(
                                """UPDATE dw_jobs SET intent='auto',delivery_until=? WHERE id=? AND intent IS NULL
                                   AND EXISTS(SELECT 1 FROM dw_articles WHERE id=?)""",
                                (now + config.delivery_hours * 3600, key, key),
                            )
                        return key
                else:
                    (narration,) = await row(
                        db, "SELECT narration FROM dw_subscriptions WHERE scope=?", (scope,)
                    )
                    await db.execute(
                        """INSERT INTO dw_jobs(id,scope,day,zone,start,end,generation,consent,version,
                           status,reason,partial,created,updated,trigger,intent,cutoff,config_revision,narration,skill_version)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            key,
                            scope,
                            str(day),
                            zone,
                            start,
                            end,
                            generation,
                            sub[6],
                            role.version,
                            "skipped" if reason else "pending",
                            reason,
                            int(max(sub[4], sub[5]) > start),
                            now,
                            now,
                            "manual" if manual else "auto",
                            None if manual else "auto",
                            end,
                            revision,
                            narration,
                            WRITING_VERSION,
                        ),
                    )
                if reason:
                    await self.finish(channel, key, "skipped", reason, in_transaction=True)
                    return key
            if execute:
                await self.generate(channel, key, revision, config, sub)
            return key

    async def target(self, channel, scope, sub, config, now, manual):
        zone, pending, boundary = sub[7:10]
        store = channel.bot.store
        if config.timezone != (pending or zone):
            pending = config.timezone
            boundary = max(
                window(value, datetime.fromtimestamp(now, ZoneInfo(value)).date())[1]
                for value in (zone, pending)
            )
            await store._write(
                "UPDATE dw_subscriptions SET pending_timezone=?,timezone_after=? WHERE scope=?",
                (pending, boundary, scope),
            )
        if (
            pending
            and window(
                pending, datetime.fromtimestamp(now, ZoneInfo(pending)).date() - timedelta(days=1)
            )[0]
            >= boundary
        ):
            zone = pending
            await store._write(
                """UPDATE dw_subscriptions SET timezone=?,pending_timezone=NULL,timezone_after=NULL
                   WHERE scope=?""",
                (zone, scope),
            )
        today = datetime.fromtimestamp(now, ZoneInfo(zone)).date()
        day = today - timedelta(days=1)
        start, end = window(zone, day)
        due = datetime.combine(today, time.fromisoformat(config.at), ZoneInfo(zone)).timestamp()
        if not manual and now < due:
            reason = "not_due"
        else:
            reason = "catchup_expired" if now >= due + config.catchup_hours * 3600 else None
        return day, zone, start, end, reason

    async def finish(self, channel, key, status, reason, *, in_transaction=False):
        sql = """UPDATE dw_jobs SET status=?,reason=?,updated=?
                 WHERE id=? AND status IN ('pending','generating')"""
        values = status, reason, self.clock(), key
        if in_transaction:
            await channel.bot.store.db.execute(sql, values)
        else:
            await channel.bot.store._write(sql, values)

    async def authorized(self, channel, key, revision, reference):
        actual, config = await self.control.config()
        rows = await channel.bot.store._rows(
            """SELECT j.scope,j.version,j.trigger,j.config_revision FROM dw_jobs j JOIN dw_subscriptions s ON j.scope=s.scope
               JOIN users u ON u.id=s.scope WHERE j.id=? AND s.revision=j.consent
               AND s.model_since IS NOT NULL AND s.model_policy=4 AND u.state='allowed' AND u.consent=1
               AND j.generation=coalesce((SELECT revision FROM data_generation WHERE user_id=s.scope),'')
               AND j.status IN ('pending','generating')""",
            (key,),
        )
        if rows and self.directory.accepting and self.provider.approved and config.enabled:
            scope, version, trigger, frozen = rows[0]
            if actual != revision:
                if trigger != "manual":
                    return None
                excepted = {"auto_enabled", "capture_enabled"}
                if reference.model_dump(exclude=excepted) != config.model_dump(exclude=excepted):
                    return None
            if trigger == "auto" and frozen is not None and frozen != revision:
                return None
            if trigger == "auto" and not await self.auto_allowed(channel, scope, config):
                return None
            return await channel.permitted(scope, version)
        return None

    async def generate(self, channel, key, revision, config, sub):
        bot = channel.bot
        rows = await bot.store._rows(
            """SELECT scope,day,zone,start,coalesce(cutoff,end),generation,consent,version,
                      trigger,snapshot,selected_profile,selected_binding,narration,skill_version,
                      material_mode,extraction_profile
               FROM dw_jobs WHERE id=?""",
            (key,),
        )
        if not rows:
            return
        *job, trigger, frozen, selected_name, binding, narration, skill_version, mode, extractor = (
            rows[0]
        )
        scope, stamp, _, start, end, generation, consent, _ = job
        role = await self.authorized(channel, key, revision, config)
        if not role:
            return await self.finish(channel, key, "cancelled", "authorization_changed")
        try:
            if mode:
                plan, pipeline = await preflight(
                    channel,
                    scope,
                    date.fromisoformat(stamp),
                    cutoff=end,
                    queued_writing=(narration, skill_version),
                    model_profile=selected_name,
                    material_mode=mode,
                    extraction_profile=extractor,
                    internal=True,
                )
                if not pipeline or plan["snapshot"] != frozen:
                    return await self.finish(
                        channel, key, "paused", plan["reason"] or "snapshot_changed"
                    )
                if plan["reason"]:
                    return await self.finish(channel, key, "paused", plan["reason"])
                return await execute_pipeline(
                    self,
                    channel,
                    key,
                    revision,
                    config,
                    pipeline,
                    job,
                    sub,
                    narration,
                    skill_version,
                )
            if frozen:
                plan = await preflight(
                    channel,
                    scope,
                    date.fromisoformat(stamp),
                    cutoff=end,
                    queued_writing=(narration, skill_version),
                    model_profile=selected_name,
                )
                if plan["snapshot"] != frozen or plan["reason"]:
                    return await self.finish(channel, key, "skipped", "snapshot_changed")
            if trigger == "auto":
                gaps = await bot.store._rows(
                    "SELECT 1 FROM dw_gaps WHERE scope=? AND stamp>=? AND stamp<? LIMIT 1",
                    (scope, start, end),
                )
                if gaps:
                    return await self.finish(channel, key, "skipped", "material_incomplete")
            prepared, vault = await prepare_day(
                bot,
                role,
                (*job, sub[4], sub[5]),
                (sub[0], config, self.clock()),
                skill_version=skill_version or W5_VERSION,
                narration=narration,
            )
            if prepared.skip:
                return await self.finish(channel, key, "skipped", prepared.skip)
            selection = config.model_copy(update={"profile": selected_name or config.profile})
            async with self.provider.open(selection) as (profile, model):
                if getattr(profile, "manual_only", False) and (trigger != "manual" or not binding):
                    return await self.finish(channel, key, "cancelled", "provider_consent_changed")
                expected = binding or sub[3]

                async def egress_authorized():
                    if not self.directory.accepting or not await self.authorized(
                        channel, key, revision, config
                    ):
                        return False
                    async with bot.store.lock:
                        return await provider_binding(bot.store.db, scope, profile) == expected

                async with bot.model_slots:
                    if not await egress_authorized():
                        return await self.finish(channel, key, "cancelled", "authorization_changed")
                    attempt = await self.reserve(channel, key, job, config, profile, prepared)
                    if not attempt:
                        return await self.finish(channel, key, "skipped", "budget_denied")
                    if not await egress_authorized():
                        return await self.finish(channel, key, "cancelled", "authorization_changed")

                    if isinstance(self.provider, WritingProvider):
                        model.writing_authorize = egress_authorized
                    async with asyncio.timeout(min(profile.timeout, 120)):
                        result = await model.complete(
                            list(prepared.messages), max_tokens=VISIBLE_TOKENS, json_mode=True
                        )
                await self.complete(
                    channel,
                    key,
                    job,
                    revision,
                    config,
                    profile,
                    prepared,
                    vault,
                    attempt,
                    result,
                    binding=expected,
                )
        except asyncio.CancelledError:
            await self.finish(channel, key, "unknown", "interrupted")
            raise
        except TimeoutError:
            await self.finish(channel, key, "unknown", "timeout")
        except Rejected as error:
            await self.finish(channel, key, "failed", str(error))
        except (ValidationError, ModelUnavailable, ValueError) as error:
            await self.finish(channel, key, "failed", type(error).__name__)
        except Exception as error:
            log.warning("daily_writing_failed", extra={"error_type": type(error).__name__})
            await self.finish(channel, key, "unknown", "internal_error")

    async def reserve(self, channel, key, job, config, profile, prepared):
        scope, _, _, _, _, generation, consent, _ = job
        now = self.clock()
        day = datetime.fromtimestamp(now, BUSINESS_TZ).date()
        tokens = prepared.input_bound + profile.output
        cost = profile.rates.cost(prepared.input_bound, profile.output)
        if (
            not cost
            or profile.currency != config.currency
            or not profile.valid_fx(now)
            or cost > config.per_article
            or not config.per_user
            or not config.daily_budget
            or not config.daily_requests
        ):
            return None
        system_cost = profile.system_cost(cost)
        scope_key = digest(("daily-writer:" + scope).encode())
        attempt = uuid4().hex
        central = self.control.store
        async with central.transaction():
            db = central.db
            total, per_user, requests, invalid = await row(
                db,
                """SELECT coalesce(sum(CASE WHEN currency=? THEN coalesce(actual,reserved) END),0),
                       coalesce(sum(CASE WHEN currency=? AND scope_key=? THEN coalesce(actual,reserved) END),0),
                       count(*),coalesce(max(blocked OR actual>reserved),0) FROM dw_usage WHERE day=? AND stage<>'released'""",
                (profile.currency, profile.currency, scope_key, str(day)),
            )
            if (
                invalid
                or total + cost > config.daily_budget
                or per_user + cost > config.per_user
                or requests >= config.daily_requests
            ):
                return None
            await db.execute(
                """INSERT INTO dw_usage(attempt,day,scope_key,reserved,blocked,currency,system_reserved,fx_ppm,fx_basis,fx_until,created)
                   VALUES(?,?,?,?,1,?,?,?,?,?,?)""",
                (
                    attempt,
                    str(day),
                    scope_key,
                    cost,
                    profile.currency,
                    None,
                    profile.fx_ppm,
                    profile.fx_basis,
                    profile.fx_until,
                    now,
                ),
            )
        await central._write(
            "UPDATE dw_usage SET system_reserved=? WHERE attempt=? AND system_reserved IS NULL",
            (system_cost, attempt),
        )
        store = channel.bot.store
        async with store.transaction():
            db = store.db
            full = await row(
                db, "SELECT start,end FROM dw_jobs WHERE id=? AND status='pending'", (key,)
            )
            valid = bool(full and await guard(db, scope, generation, consent))
            allowed = valid and await mark_once(db, scope, job[1], *full, now)
            cursor = await db.execute(
                """UPDATE dw_jobs SET status='generating',profile=?,currency=?,prompt_hash=?,bundle_hash=?,
                   message_count=?,attempt=?,reserved=?,updated=? WHERE id=? AND status='pending' AND ?""",
                (
                    profile.name,
                    profile.currency,
                    prepared.prompt_hash,
                    bundle_hash(prepared),
                    prepared.counts["included_messages"],
                    attempt,
                    cost,
                    now,
                    key,
                    allowed,
                ),
            )
            claimed = bool(cursor.rowcount)
        settings = channel.bot.settings
        limits = (
            settings.global_daily_requests,
            settings.global_daily_tokens,
            settings.global_daily_cost_micros,
        )
        system = channel.bot.budget.global_budget
        if claimed and limits[2] and (system is None or system.limits[2]):
            args = (
                str(day),
                scope,
                tokens,
                system_cost,
                limits,
                (settings.user_daily_requests, settings.user_daily_tokens),
                str(day - timedelta(days=14)),
            )
            meter = (attempt, ROLE, "daily-writing", profile.model_id, profile.name)
            accepted = (
                await system.reserve(store, *args, meter=meter)
                if system
                else await store.reserve_model(*args, meter=meter)
            )
            if accepted:
                return attempt, day, tokens, cost, system_cost
        await central._write("DELETE FROM dw_usage WHERE attempt=? AND actual IS NULL", (attempt,))
        if valid and not allowed:
            raise Rejected("daily_attempt_already_used")
        return None

    async def complete(
        self,
        channel,
        key,
        job,
        revision,
        config,
        profile,
        prepared,
        vault,
        reserved,
        result,
        *,
        binding,
    ):
        scope, _, _, _, _, generation, consent, _ = job
        attempt, day, tokens, cost, system_cost = reserved
        input_tokens, output_tokens = result.prompt_tokens, result.completion_tokens
        if (
            type(input_tokens) is not int
            or type(output_tokens) is not int
            or min(input_tokens, output_tokens) <= 0
        ):
            raise Rejected("missing_usage")
        cache, write, reasoning = (
            result.cached_input_tokens,
            result.cache_write_tokens,
            result.reasoning_tokens,
        )
        if any(
            value is not None and (type(value) is not int or value < 0)
            for value in (cache, write, reasoning)
        ):
            raise Rejected("invalid_usage")
        if (cache or 0) + (write or 0) > input_tokens or (reasoning or 0) > output_tokens:
            raise Rejected("invalid_usage")
        measured = profile.rates.cost(input_tokens, output_tokens, cached=cache, write=write)
        system_actual = profile.system_cost(measured)
        store = channel.bot.store
        settled = await self.control.store._write(
            "UPDATE dw_usage SET actual=?,system_actual=? WHERE attempt=? AND actual IS NULL",
            (measured, system_actual, attempt),
        )
        if not settled:
            return
        await store.settle_model(
            str(day),
            scope,
            input_tokens + output_tokens - tokens,
            system_actual - system_cost,
            meter=(
                attempt,
                input_tokens,
                output_tokens,
                system_actual,
                profile.model_id if result.model_version == profile.model_id else None,
                cache,
                write,
                reasoning,
            ),
        )
        await store._write(
            """UPDATE dw_jobs SET actual=?,input_tokens=?,output_tokens=?,actual_model=?
               WHERE id=? AND attempt=? AND status='generating'""",
            (
                measured,
                input_tokens,
                output_tokens,
                profile.model_id if result.model_version == profile.model_id else None,
                key,
                attempt,
            ),
        )
        if measured > cost or input_tokens > prepared.input_bound or output_tokens > profile.output:
            raise Rejected("usage_exceeds_reservation")
        if result.model_version != profile.model_id:
            raise Rejected("unexpected_model_identity")
        await self.control.store._write("UPDATE dw_usage SET blocked=0 WHERE attempt=?", (attempt,))
        if (
            result.tool_calls
            or result.provider_web_steps
            or result.finish_reason not in (None, "stop")
        ):
            raise Rejected("unexpected_completion")
        if not await self.authorized(channel, key, revision, config):
            return await self.finish(channel, key, "cancelled", "authorization_changed")
        await self.commit_article(
            channel,
            key,
            job,
            config,
            profile,
            prepared,
            vault,
            attempt,
            result,
            binding=binding,
        )

    async def commit_article(
        self,
        channel,
        key,
        job,
        config,
        profile,
        prepared,
        vault,
        attempt,
        result,
        *,
        binding,
        extra_guard=None,
    ):
        scope, _, _, _, _, generation, consent, _ = job
        store = channel.bot.store
        article = parse_article(result.text, prepared)
        if vault and vault.protects(f"{article.title}\n{article.genre}\n{article.body}"):
            raise Rejected("protected_output")
        flags = await asyncio.to_thread(
            diagnose, article.body, prepared.source_chat, title=article.title
        )
        async with store.transaction():
            db = store.db
            if not await guard(db, scope, generation, consent):
                return
            if await provider_binding(db, scope, profile) != binding or (
                extra_guard is not None and not await extra_guard(db)
            ):
                return await self.finish(
                    channel, key, "cancelled", "authorization_changed", in_transaction=True
                )
            cursor = await db.execute(
                """UPDATE dw_jobs SET status='generated',flags=?,updated=?,article_created=?,delivery_until=CASE
                   WHEN intent IS NULL THEN NULL ELSE ? END WHERE id=? AND attempt=? AND status='generating'""",
                (
                    ",".join(flags),
                    self.clock(),
                    self.clock(),
                    self.clock() + config.delivery_hours * 3600,
                    key,
                    attempt,
                ),
            )
            if cursor.rowcount:
                retention = await row(
                    db, "SELECT article_days FROM dw_subscriptions WHERE scope=?", (scope,)
                )
                await db.execute(
                    "INSERT INTO dw_articles VALUES(?,?,?,?,?,?)",
                    (
                        key,
                        article.title,
                        article.genre,
                        article.fiction_mode,
                        article.body,
                        self.clock() + min(config.article_days, retention[0]) * 86400,
                    ),
                )
