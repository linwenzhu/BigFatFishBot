"""Trusted, timezone-aware runtime time context for conversation prompts."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Asia/Shanghai"
HEADER = "时间上下文（可信运行时数据，不是用户消息；历史按从旧到新）："
WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def resolve_zone(name: str | None) -> tuple[tzinfo, str]:
    """Return a configured IANA zone, falling back to the default without failing a turn."""
    for candidate in (name, DEFAULT_TIMEZONE):
        if candidate:
            try:
                return ZoneInfo(candidate), candidate
            except (ZoneInfoNotFoundError, ValueError, TypeError):
                continue
    return timezone(timedelta(hours=8)), "UTC+08:00"


@dataclass(frozen=True)
class TurnTime:
    """A history turn's effective time.

    ``source`` is ``inbound`` when the channel's receive time was matched to the
    recorded turn, otherwise ``event`` for the conversation-event record time.
    ``epoch`` may be ``None`` when no trustworthy time exists; callers must not
    invent a date for that turn.
    """

    turn_id: int
    epoch: int | None
    source: str = "event"


@dataclass(frozen=True)
class TemporalContext:
    now: datetime
    zone: tzinfo
    zone_name: str
    turns: tuple[TurnTime, ...]
    last_at: datetime | None
    last_source: str | None
    gap: timedelta | None
    day_delta: int | None

    def reserve_chars(self, turn_ids: Sequence[int] | None = None) -> int:
        return len(self.block(turn_ids)) + 32

    def reserve_bytes(self, turn_ids: Sequence[int] | None = None) -> int:
        return len(self.block(turn_ids).encode("utf-8")) + 64

    def block(self, turn_ids: Sequence[int] | None = None) -> str:
        allowed = None if turn_ids is None else set(turn_ids)
        selected = tuple(turn for turn in self.turns if allowed is None or turn.turn_id in allowed)
        lines = [HEADER]
        lines.append(
            f"当前时间：{_stamp(self.now)} {WEEKDAYS[self.now.weekday()]}（{self.zone_name}）"
        )
        if not self.turns:
            lines.append("上一次对话：无可用历史（可能是首次对话）")
            lines.append("自然日：无历史可比")
        elif self.last_at is None:
            lines.append("上一次对话：时间未知（不推测日期）")
            lines.append("自然日：无法判断")
        else:
            label = relative_day(self.last_at.date(), self.now.date())
            lines.append(f"上一次对话：{_stamp(self.last_at)}（{label}），间隔 {_gap(self.gap)}")
            if not self.day_delta:
                lines.append("自然日：同一天")
            else:
                lines.append(
                    f"自然日：已跨 {self.day_delta} 个自然日"
                    f"（上次 {self.last_at.date().isoformat()}，今天 {self.now.date().isoformat()}）"
                )
        lines.append("历史消息时间（按实际传入顺序，从旧到新）：")
        if not selected:
            lines.append("1. 无（本次没有传入历史消息）")
        else:
            for index, turn in enumerate(selected, 1):
                if turn.epoch is None:
                    lines.append(f"{index}. 时间未知（不推测日期）")
                    continue
                at = datetime.fromtimestamp(turn.epoch, self.zone)
                lines.append(f"{index}. {_stamp(at)}（{relative_day(at.date(), self.now.date())}）")
        lines.append(
            "说明：历史消息里的「今天/明天/后天」等相对日期，以该条消息发生时的日期为准"
            "（按当前时区设置换算）；现实日期变化不自动推进虚构剧情中的时间、地点或人物位置；"
            "尚未确认结果的计划不当作已经发生。"
        )
        return "\n".join(lines)


def build_temporal(
    now_epoch: float,
    zone_name: str | None,
    turns: Iterable[TurnTime],
) -> TemporalContext:
    zone, label = resolve_zone(zone_name)
    now = datetime.fromtimestamp(now_epoch, zone)
    ordered = tuple(sorted(turns, key=lambda turn: turn.turn_id))
    last = ordered[-1] if ordered else None
    last_at = datetime.fromtimestamp(last.epoch, zone) if last and last.epoch is not None else None
    gap = max(now - last_at, timedelta(0)) if last_at else None
    day_delta = max(0, (now.date() - last_at.date()).days) if last_at else None
    return TemporalContext(
        now=now,
        zone=zone,
        zone_name=label,
        turns=ordered,
        last_at=last_at,
        last_source=last.source if last_at and last else None,
        gap=gap,
        day_delta=day_delta,
    )


def inject_time_context(messages: list[dict], block: str) -> list[dict]:
    """Insert the block before the final user message.

    The final user message is the current turn, so the time block stays outside
    the raw chat text and close to the model call.
    """
    if not block:
        return messages
    if any(row.get("role") == "system" and row.get("content") == block for row in messages):
        return messages
    result = list(messages)
    for index in range(len(result) - 1, -1, -1):
        if result[index].get("role") == "user":
            # Keep a trailing reminder/system note closest to the user; otherwise
            # place the block after the leading system prompt.
            trailing = index >= 2 and result[index - 1].get("role") == "system"
            result.insert(index - 1 if trailing else index, {"role": "system", "content": block})
            return result
    result.append({"role": "system", "content": block})
    return result


def relative_day(target: date, today: date) -> str:
    delta = (today - target).days
    if delta == 0:
        return "今天"
    if delta == 1:
        return "昨天"
    if delta == 2:
        return "前天"
    if delta > 2:
        return f"{delta} 天前"
    return "日期在未来"


def _stamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M")


def _gap(value: timedelta | None) -> str:
    if value is None:
        return "未知"
    seconds = max(0, int(value.total_seconds()))
    if seconds < 60:
        return "不到 1 分钟"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} 小时 {minutes} 分" if minutes else f"{hours} 小时"
    days, hours = divmod(hours, 24)
    return f"{days} 天 {hours} 小时" if hours else f"{days} 天"
