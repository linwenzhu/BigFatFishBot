"""Explicitly opted-in trial recordings. This module has no prompt read path."""

import hashlib
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .files import private_dir

if TYPE_CHECKING:
    from .store import Store

QUALITY_TTL = 30 * 86400


@dataclass(frozen=True)
class Delivered:
    parts: tuple[str, ...] = ()
    state: str = "partial"

    @property
    def text(self):
        return "\n".join(self.parts)

    @property
    def complete(self):
        return self.state == "accepted"


NOTICE = (
    "质量改进记录独立保存双方原文和评价 30 天，压缩不会删除。"
    "用于授权的本地质量分析。不要输入敏感信息。自愿参加请发 /quality consent；"
    "用 /quality withdraw 可撤回并删除语料与评价。已有聊天不会补录。"
    "直接发送 /good 或 /bad 可评价最近一轮，/quality recent 查看历史编号。"
)


def config_revision(
    persona, context_chars, max_output, history_turns, director, runtime=None
) -> str:
    data = (
        persona.model_dump(mode="json"),
        context_chars,
        max_output,
        history_turns,
        director,
        runtime,
    )
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()


def capture_fields(draft, delivered):
    if not draft or not delivered.parts:
        return {}
    metadata = draft["metadata"] | {
        "delivery": delivered.state,
        "reply_chars": len(delivered.text),
        "parts": len(delivered.parts),
    }
    return dict(
        quality=(draft["question"], delivered.text, draft["config_revision"]),
        quality_capture=(metadata, [len(part) for part in delivered.parts]),
    )


class Quality:
    def __init__(self, store: "Store") -> None:
        self.store = store

    async def command(self, user, persona, command, arg, *, allowed):
        if command == "/quality":
            if arg == "withdraw":
                async with self.store.transaction():
                    await self.store.db.execute(
                        "DELETE FROM quality_permission WHERE user_id=?", (user,)
                    )
                    await self.store.bump_generation(user)
                return "已撤回并删除质量语料。当前聊天记忆可用 /forget 清除。"
            if arg == "recent" and allowed:
                rows = await self.store._rows(
                    "SELECT event_id FROM quality_turns WHERE user_id=? AND persona_id=? AND created>? "
                    "ORDER BY created DESC,rowid DESC LIMIT 5",
                    (user, persona, int(time.time()) - QUALITY_TTL),
                )
                return "\n".join(row[0] for row in rows) or "没有可评价的当前人格回复。"
            if arg != "consent":
                return NOTICE
            if not allowed:
                return "请先完成聊天审批和存储同意。"
            async with self.store.transaction():
                inserted = await self.store.db.execute(
                    "INSERT OR IGNORE INTO quality_permission VALUES (?,?)",
                    (user, int(time.time())),
                )
                if inserted.rowcount:
                    await self.store.bump_generation(user)
            return "已开启质量记录。从下一条聊天起保存，30 天自动到期。"
        if not allowed:
            return "请先完成聊天审批和存储同意。"
        kind = command[1:]
        fields = arg.split(maxsplit=1)
        explicit = bool(fields and re.fullmatch(r"[0-9a-f]{32}", fields[0]))
        target = fields[0] if explicit else ""
        note = (fields[1] if len(fields) > 1 else "") if explicit else arg
        if len(note) > 1000:
            return "反馈最多 1000 字。"
        if kind in {"rewrite", "feedback"} and not note.strip():
            return "请附上理想回复。" if kind == "rewrite" else "请附上反馈内容。"
        now = int(time.time())
        async with self.store.transaction():
            async with self.store.db.execute(
                "SELECT event_id FROM quality_turns WHERE user_id=? AND persona_id=? AND created>? "
                "AND (?='' OR event_id=?) ORDER BY created DESC,rowid DESC LIMIT 1",
                (user, persona, now - QUALITY_TTL, target, target),
            ) as cursor:
                row = await cursor.fetchone()
            if not row:
                return "没有可评价的当前人格回复。查看 /quality 了解授权。"
            if kind in {"good", "bad"}:
                await self.store.db.execute(
                    "DELETE FROM quality_feedback WHERE event_id=? AND kind IN ('good','bad') AND kind<>?",
                    (row[0], kind),
                )
            await self.store.db.execute(
                "INSERT INTO quality_feedback VALUES (?,?,?,?) ON CONFLICT(event_id,kind) "
                "DO UPDATE SET created=excluded.created,note=excluded.note",
                (row[0], kind, now, note),
            )
        return "已保存人工修正。" if kind == "rewrite" else "已记录反馈。"


def write_new(path: Path, data: dict) -> None:
    private_dir(path.parent)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
    ) as output:
        json.dump(data, output, ensure_ascii=False, indent=2)
        output.write("\n")


def export(database: Path, scope: str, output: Path, *, include_text=False) -> None:
    from .quality_platform import BASE, encode_export, metadata

    if not re.fullmatch(r"[0-9a-f]{32}", scope):
        raise ValueError("需要明确指定一个申请编号")
    fmt = output.suffix.lower().lstrip(".")
    if fmt not in {"json", "jsonl", "csv", "xlsx"}:
        raise ValueError("导出扩展名必须为 JSON、JSONL、CSV 或 XLSX")
    with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
        connection.execute("BEGIN")
        has_capture = connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='quality_capture'"
        ).fetchone()
        if has_capture:
            statement = (
                BASE
                if include_text
                else BASE.replace(
                    "r.note,r.rewrite,q.question,q.reply", "NULL,r.rewrite<>'',NULL,NULL"
                )
            )
            stored = connection.execute(
                statement + " AND q.user_id=? ORDER BY q.created,q.rowid",
                (int(time.time()) - QUALITY_TTL, scope),
            )
        else:
            stored = connection.execute(
                """SELECT q.event_id,q.user_id,q.persona_id,q.persona_version,q.config_revision,q.model,q.created,
                          NULL,NULL,NULL,NULL,NULL,NULL,
                          CASE WHEN ? THEN q.question END,CASE WHEN ? THEN q.reply END,
                          (SELECT kind FROM quality_feedback WHERE event_id=q.event_id AND kind IN ('good','bad')
                           ORDER BY created DESC,rowid DESC LIMIT 1),
                          EXISTS(SELECT 1 FROM quality_feedback WHERE event_id=q.event_id),
                          EXISTS(SELECT 1 FROM quality_feedback WHERE event_id=q.event_id AND kind='rewrite')
                   FROM quality_turns q JOIN quality_permission p USING(user_id) JOIN users u ON q.user_id=u.id
                   WHERE q.user_id=? AND q.created>? AND q.created>=p.enabled_at AND u.consent=1
                   ORDER BY q.created,q.rowid""",
                (include_text, include_text, scope, int(time.time()) - QUALITY_TTL),
            )
        rows = []
        for record in stored:
            info = json.loads(record[7]) if record[7] else {}
            row = metadata(
                record,
                info.get("channel", "unknown"),
                lambda value, _: hashlib.sha256(value.encode()).hexdigest()[:24],
            )
            if include_text:
                row.update(
                    question=record[13],
                    reply=record[14],
                    review_note=record[11],
                    review_rewrite=record[12],
                )
                row["feedback"] = [
                    dict(kind=kind, created=created, note=note)
                    for kind, created, note in connection.execute(
                        "SELECT kind,created,note FROM quality_feedback WHERE event_id=? ORDER BY created,rowid",
                        (row["event_id"],),
                    )
                ]
            rows.append(row)
    if len(rows) > (100 if include_text else 5000):
        raise ValueError("导出超过范围上限")
    private_dir(output.parent)
    payload, _ = encode_export(rows, fmt)
    audit_path = output.with_name(output.name + ".audit.json")
    if os.path.lexists(output):
        raise FileExistsError(output)
    write_new(
        audit_path,
        {
            "created": int(time.time()),
            "format": fmt,
            "rows": len(rows),
            "include_text": include_text,
            "operation": "prepare_export",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "retention_days": 30,
        },
    )
    with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(payload)


def analyze(source: Path, output: Path) -> None:
    from .quality_platform import statistics, suggest

    rows = (
        [json.loads(line) for line in source.read_text().splitlines() if line.strip()]
        if source.suffix == ".jsonl"
        else json.loads(source.read_text())["turns"]
    )
    last = {}
    advice = {}
    issues = []
    examples = []
    for row in rows:
        text = row.get("reply", "").strip()
        scope = (
            row.get("channel", "unknown"),
            row.get("user", row.get("user_id")),
            row.get("persona", row.get("persona_id")),
        )
        flags = suggest(text)
        if re.search(r"作为(?:一名)?AI|有什么可以帮|希望以上|感谢您的分享", text, re.I):
            flags.append("assistant_language")
        if text and text[:20] == last.get(scope):
            flags.append("repeated_opening")
        if re.fullmatch(r"[嗯哦好行在。！、，\s]+", text):
            flags.append("potential_passivity")
        if re.search(r"我已经|昨天|确定|肯定", text):
            flags.append("review_continuity_and_character_fit")
        last[scope] = text[:20]
        feedback = {item["kind"] for item in row.get("feedback", [])}
        if feedback & {"bad", "rewrite"}:
            flags.append("human_requested_review")
        if flags:
            issues.append({"event_id": row["event_id"], "flags": flags})
            for flag in flags:
                advice[flag] = advice.get(flag, 0) + 1
        row.setdefault(
            "sentiment", "bad" if "bad" in feedback else "good" if "good" in feedback else "unrated"
        )
        row.setdefault("persona", scope[2])
        row.setdefault("channel", scope[0])
        row.setdefault("version", row.get("persona_version", 1))
        row.setdefault("rewrite", "rewrite" in feedback)
        row.setdefault("evaluated", bool(feedback))
        row.setdefault("labels", [])
        if row.get("status") in {"reviewed", "candidate"}:
            examples.append(
                {
                    "event_id": row["event_id"],
                    "persona": row["persona"],
                    "sentiment": row["sentiment"],
                }
            )
    write_new(
        output,
        {
            **statistics(rows),
            "flag_counts": advice,
            "review_candidates": issues,
            "reviewed_case_references": examples[:30],
            "sample_limit": "描述性统计。低样本、未评价和未复核的规则标记无法证明质量变化。",
            "advice": [
                "核对事实来源与剧情时间，区分意愿、提议和已发生事件。",
                "用已有兴趣或未完成话题写少量候选例句，交作者人工审核。",
            ],
        },
    )
