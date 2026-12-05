"""Local quality review and export. Runtime prompts never read this module."""

import csv
import io
import json
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font, PatternFill
from pydantic import BaseModel, ConfigDict, Field

from .quality import QUALITY_TTL

TAGS = {
    "common": (
        "回复过长",
        "过度解释",
        "答非所问",
        "重复用户内容",
        "机械总结",
        "不必要的追问",
        "说教感",
        "冷漠或不礼貌",
        "过度安慰",
        "错误理解上下文",
        "人格不一致",
        "记忆错误",
        "虚构共同经历",
        "事实错误",
        "工具结果使用错误",
        "消息分片不自然",
    ),
    "ace_taffy": (
        "不像塔菲",
        "自称不符合原版 Skill",
        "喵尾过多或过少",
        "缺少直播口语感",
        "缺少接梗能力",
        "吐槽生硬",
        "观众关系定位错误",
        "普通 AI 助手式回答",
    ),
    "shen_jianwei": (
        "对林照晚过于冷漠",
        "缺少姐姐对妹妹的熟悉感",
        "缺少队友之间的亲近感",
        "情绪理解错误",
        "人格语气过于正式",
        "用户身份错误",
        "过度剧情演绎",
        "剧情信息泄露",
    ),
}
STATUS = Literal["pending", "reviewed", "excluded", "candidate"]
FORMATS = Literal["json", "jsonl", "csv", "xlsx"]
CandidateKind = Literal[
    "prompt_patch", "dialogue_example", "expression_rule", "regression", "retrieval"
]
RETENTION_NOTICE = "原记录最多保留30天。本地导出副本由持有人按该期限或撤回请求删除。"
CANDIDATE_STEPS = {
    "prompt_patch": "从对应问题写一条最小的正向提示。保留角色事实、权限和隐藏剧情边界。",
    "dialogue_example": "另写合成的前文、输入和回复。保留互动结构，替换人物经历和具体事件。",
    "expression_rule": "提出一句可泛化的表达原则，标注适用场合和不适用的反例。",
    "regression": "用虚构场景复现问题，写可判定的失败条件和人工 0–4 复核要点。",
    "retrieval": "用合成的场景、上下文和表达方式建立一条待审检索记录。",
}


class QualityFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["qq", "ilink", "unknown"] | None = None
    user: str | None = Field(None, pattern=r"^[a-f0-9]{24}$")
    persona: str | None = Field(None, max_length=64)
    version: int | None = Field(None, ge=1)
    skill_version: str | None = Field(None, max_length=80)
    engine: str | None = Field(None, max_length=80)
    actual_model: str | None = Field(None, max_length=80)
    since: int | None = Field(None, ge=0)
    until: int | None = Field(None, ge=0)
    sentiment: Literal["good", "bad", "unrated"] | None = None
    rewrite: bool | None = None
    label: str | None = Field(None, max_length=80)
    status: STATUS | None = None
    dataset: Literal["positive", "failure", "rewrite"] | None = None


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: STATUS
    labels: list[str] = Field(default_factory=list, max_length=24)
    note: str = Field("", max_length=1000)
    rewrite: str = Field("", max_length=3000)


BASE = """
 SELECT q.event_id,q.user_id,q.persona_id,q.persona_version,q.config_revision,q.model,q.created,
        c.metadata,c.parts,r.status,r.labels,r.note,r.rewrite,q.question,q.reply,
        (SELECT kind FROM quality_feedback f WHERE f.event_id=q.event_id
         AND kind IN ('good','bad') ORDER BY created DESC,rowid DESC LIMIT 1),
        EXISTS(SELECT 1 FROM quality_feedback f WHERE f.event_id=q.event_id),
        EXISTS(SELECT 1 FROM quality_feedback f WHERE f.event_id=q.event_id AND kind='rewrite')
 FROM quality_turns q JOIN quality_permission p USING(user_id) JOIN users u ON u.id=q.user_id
 LEFT JOIN quality_capture c USING(event_id) LEFT JOIN quality_review r USING(event_id)
 WHERE q.created>? AND u.consent=1 AND q.created>=p.enabled_at
"""


def json_value(value, default):
    return json.loads(value) if value else default


def metadata(row, name, alias):
    (
        event,
        user,
        persona,
        version,
        digest,
        model,
        created,
        captured,
        parts,
        status,
        labels,
        _,
        rewrite,
        _,
        _,
        rating,
        has_feedback,
        user_rewrite,
    ) = row
    fields = (
        "skill",
        "skill_version",
        "skill_commit",
        "engine",
        "engine_version",
        "runtime_release",
        "fallback",
        "actual_model",
        "model_provider",
        "model_options",
        "prompt_config",
        "layout",
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "cache_write_tokens",
        "reasoning_tokens",
        "finish_reason",
        "estimated_micros",
        "delivery",
    )
    generation = dict.fromkeys(fields, "unknown") | json_value(captured, {})
    return {
        "event_id": event,
        "user": alias(user, name if name != "unknown" else None),
        "channel": name,
        "persona": persona,
        "version": version,
        "created": created,
        "config_revision": digest,
        "configured_model": model,
        "generation": generation,
        "status": status or "pending",
        "labels": json_value(labels, []),
        "sentiment": rating or "unrated",
        "evaluated": bool(has_feedback or rewrite),
        "rewrite": bool(rewrite or user_rewrite),
        "length": generation.get("reply_chars"),
        "fragments": generation.get("parts"),
    }


def accepts(row, criteria):
    if any(
        getattr(criteria, key) is not None and getattr(criteria, key) != row[key]
        for key in ("channel", "user", "persona", "version", "sentiment", "rewrite", "status")
    ):
        return False
    generation = row["generation"]
    if any(
        getattr(criteria, key) is not None
        and getattr(criteria, key) != generation.get(key, "unknown")
        for key in ("skill_version", "engine", "actual_model")
    ):
        return False
    if criteria.since is not None and row["created"] < criteria.since:
        return False
    if criteria.until is not None and row["created"] > criteria.until:
        return False
    if criteria.label is not None and criteria.label not in row["labels"]:
        return False
    datasets = {
        "positive": row["sentiment"] == "good" and row["status"] in {"reviewed", "candidate"},
        "failure": row["status"] != "excluded"
        and (row["sentiment"] == "bad" or (row["labels"] and row["status"] != "pending")),
        "rewrite": row["rewrite"] and row["status"] != "excluded",
    }
    return not criteria.dataset or bool(datasets[criteria.dataset])


async def select_rows(scopes, alias, criteria, *, raw=False):
    selected = []
    for channel, service in scopes:
        if channel and criteria.channel and criteria.channel != channel:
            continue
        store = service.bot.store
        # Read only scalar metadata on list and default export paths.
        sql = (
            BASE
            if raw
            else BASE.replace("r.note,r.rewrite,q.question,q.reply", "NULL,r.rewrite<>'',NULL,NULL")
        )
        params = (int(time.time()) - QUALITY_TTL,)
        if criteria.user:
            aliases = await store._rows("SELECT user_id FROM quality_permission")
            identifier = next(
                (
                    user
                    for (user,) in aliases
                    if alias(
                        user,
                        channel or (None if criteria.channel == "unknown" else criteria.channel),
                    )
                    == criteria.user
                ),
                None,
            )
            if identifier:
                sql += " AND q.user_id=?"
                params += (identifier,)
            elif raw or channel:
                continue
        rows = await store._rows(sql, params)
        for row in rows:
            name = channel or json_value(row[7], {}).get("channel", "unknown")
            item = metadata(row, name, alias)
            if accepts(item, criteria):
                if raw:
                    item.update(
                        question=row[13],
                        reply=row[14],
                        review_note=row[11] or "",
                        review_rewrite=row[12] or "",
                        confirmed_fragments=split_delivered(row[14], json_value(row[8], []))
                        if row[8]
                        else None,
                    )
                selected.append(item)
    return sorted(selected, key=lambda row: (-row["created"], row["event_id"]))


def split_delivered(reply, lengths):
    fragments = []
    offset = 0
    for length in lengths:
        fragments.append(reply[offset : offset + length])
        offset += length + 1
    return fragments


def suggest(reply):
    suggestions = []
    if len(reply) > 160:
        suggestions.append("回复过长")
    if re.search(r"总的来说|综上所述|希望(?:以上|这能)", reply):
        suggestions.append("机械总结")
    if reply.count("？") + reply.count("?") > 2:
        suggestions.append("不必要的追问")
    return suggestions


async def inspect_turn(store, event):
    rows = await store._rows(BASE + " AND q.event_id=?", (int(time.time()) - QUALITY_TTL, event))
    return rows[0] if rows else None


async def audit(store, action, target, *, ok=True):
    await store._write(
        "INSERT INTO admin_audit(action,target,ok,created) VALUES(?,?,?,?)",
        (action, target, int(ok), int(time.time())),
    )


async def review_turn(store, event, persona, review):
    labels = sorted(set(review.labels))
    if set(labels) - set(TAGS["common"] + TAGS.get(persona, ())):
        raise ValueError("包含不适用的质量标签")
    # Atomic condition on active consent and retention prevents re-creating a deleted review.
    changed = await store._write(
        """INSERT INTO quality_review SELECT q.event_id,?,?,?,? FROM quality_turns q
           JOIN quality_permission p USING(user_id) JOIN users u ON q.user_id=u.id
           WHERE q.event_id=? AND q.created>? AND q.created>=p.enabled_at AND u.consent=1
           ON CONFLICT(event_id) DO UPDATE SET status=excluded.status, labels=excluded.labels,
           note=excluded.note,rewrite=excluded.rewrite""",
        (
            review.status,
            json.dumps(labels, ensure_ascii=False),
            review.note,
            review.rewrite,
            event,
            int(time.time()) - QUALITY_TTL,
        ),
    )
    return bool(changed)


async def candidate(store, event, kind, labels):
    # Candidate text deliberately derives only from the curated taxonomy, not private dialogue.
    guidance = {
        "kind": kind,
        "issue_labels": labels,
        "cross_user_eligible": False,
        "proposal": CANDIDATE_STEPS[kind],
        "verification": "用合成场景和固定留出集对照。由作者审核，草案无需进入线上提示词。",
    }
    identifier = uuid4().hex
    changed = await store._write(
        """INSERT INTO quality_candidate SELECT ?,q.event_id,
           coalesce((SELECT max(version) FROM quality_candidate WHERE event_id=q.event_id AND kind=?),0)+1,
           ?,?,? FROM quality_turns q JOIN quality_review r USING(event_id)
           JOIN quality_permission p USING(user_id) JOIN users u ON q.user_id=u.id
           WHERE q.event_id=? AND r.status IN ('reviewed','candidate') AND q.created>?
           AND q.created>=p.enabled_at AND u.consent=1""",
        (
            identifier,
            kind,
            kind,
            json.dumps(guidance, ensure_ascii=False),
            int(time.time()),
            event,
            int(time.time()) - QUALITY_TTL,
        ),
    )
    return identifier if changed else None


def statistics(rows, authorized=0):
    def stats(group):
        good = sum(row["sentiment"] == "good" for row in group)
        bad = sum(row["sentiment"] == "bad" for row in group)
        reviewed = sum(row["evaluated"] for row in group)
        return {
            "turns": len(group),
            "good": good,
            "bad": bad,
            "rated": good + bad,
            "evaluated": reviewed,
            "rewrites": sum(row["rewrite"] for row in group),
            "coverage": reviewed / len(group) if group else None,
            "positive_rate": good / (good + bad) if good + bad else None,
        }

    groupings = {
        "personas": defaultdict(list),
        "channels": defaultdict(list),
        "days": defaultdict(list),
    }
    tz = timezone(timedelta(hours=8))
    for row in rows:
        groupings["personas"][(row["persona"], row["version"])].append(row)
        groupings["channels"][row["channel"]].append(row)
        groupings["days"][datetime.fromtimestamp(row["created"], tz).date().isoformat()].append(row)
    lengths, parts = Counter(), Counter()
    for row in rows:
        size = row.get("length")
        lengths[
            "unknown"
            if size is None
            else "0–40"
            if size <= 40
            else "41–80"
            if size <= 80
            else "81–160"
            if size <= 160
            else "161+"
        ] += 1
        parts[str(row.get("fragments") or "unknown")] += 1
    today = datetime.now(tz).date()
    daily = {d: stats(g) for d, g in sorted(groupings["days"].items())}
    return stats(rows) | {
        "authorized": authorized,
        "tags": dict(Counter(tag for row in rows for tag in row["labels"])),
        "personas": [
            {"persona": key[0], "version": key[1], **stats(group)}
            for key, group in sorted(groupings["personas"].items())
        ],
        "channels": {key: stats(group) for key, group in sorted(groupings["channels"].items())},
        "days": daily,
        "trend_7": {
            key: value
            for key, value in daily.items()
            if key >= (today - timedelta(days=6)).isoformat()
        },
        "trend_30": daily,
        "lengths": dict(lengths),
        "fragments": dict(parts),
        "retention_days": 30,
    }


def encode_export(rows, fmt):
    if fmt in {"json", "jsonl"}:
        body = (
            json.dumps(
                {"retention_days": 30, "retention": RETENTION_NOTICE, "turns": rows},
                ensure_ascii=False,
                indent=2,
            )
            if fmt == "json"
            else "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
        )
        return (
            body + "\n"
        ).encode(), "application/json" if fmt == "json" else "application/x-ndjson"
    keys = list(rows[0]) if rows else ["event_id", "persona", "channel"]

    def values():
        yield keys
        for row in rows:
            yield [
                json.dumps(row.get(key), ensure_ascii=False)
                if isinstance(row.get(key), (dict, list))
                else row.get(key)
                for key in keys
            ]

    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        for row in values():
            writer.writerow(
                [
                    "'" + value
                    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@"))
                    else value
                    for value in row
                ]
            )
        return buffer.getvalue().encode("utf-8-sig"), "text/csv"
    book = Workbook()
    sheet = book.active
    sheet.title = "质量语料"
    sheet.append([RETENTION_NOTICE])
    for index, row in enumerate(values(), 2):
        sheet.append(
            [
                ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value
                for value in row
            ]
        )
        for cell in sheet[index]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            if index == 2:
                cell.font = Font(name="Helvetica Neue", color="FFFFFF", bold=True)
                cell.fill = PatternFill("solid", fgColor="23334A")
    sheet.freeze_panes = "A3"
    sheet.auto_filter.ref = f"A2:{sheet.cell(sheet.max_row, len(keys)).coordinate}"
    for column in sheet.iter_cols(min_row=2, max_row=2):
        sheet.column_dimensions[column[0].column_letter].width = 24
    output = io.BytesIO()
    book.save(output)
    return output.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
