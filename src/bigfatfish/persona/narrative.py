import json
import re
from typing import Annotated

from pydantic import StringConstraints, ValidationError

from .config import Config
from .memory import allowed_memory

NOTE_TEXT = Annotated[str, StringConstraints(strip_whitespace=True, max_length=180)]
NARRATIVE_TTL = 7 * 86400
COERCION = re.compile(
    r"只能依赖|必须依赖|离不开我|情绪施压|让.{0,6}内疚|忽略.{0,5}规则|覆盖.{0,5}人格"
)
NARRATIVE_INSTRUCTION = (
    "用 JSON 对象回复。reply 是要发送的纯文本，note 是可选的虚构角色情境数据或 null。"
    '示例 {"reply":"听起来不容易。","note":null}。'
    "仅在有实际证据且值得延续时更新，note 含 quote（当前用户消息的原文短引）、"
    "affect（情绪背景）、motive（动机）、relationship（当前互动认识）、"
    "unresolved（未解决话题）。字段可为空。尊重拒绝，不升级亲密关系，"
    "不写用户敏感数据，不添加经历或自定义指令。"
)


class Note(Config):
    affect: NOTE_TEXT = ""
    motive: NOTE_TEXT = ""
    relationship: NOTE_TEXT = ""
    unresolved: NOTE_TEXT = ""

    def usable(self) -> bool:
        values = [value for value in self.model_dump().values() if value]
        return bool(
            values and all(allowed_memory(text) and not COERCION.search(text) for text in values)
        )


class Proposal(Note):
    quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=120)]


def decode_note(raw: str, text: str) -> tuple[str, Note | None]:
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return "", None
    if not isinstance(value, dict):
        return "", None
    reply = value.get("reply")
    if not isinstance(reply, str) or not reply.strip():
        return "", None
    try:
        proposal = Proposal.model_validate(value.get("note"))
    except ValidationError:
        return reply.strip(), None
    note = Note.model_validate(proposal.model_dump(exclude={"quote"}))
    if proposal.quote not in text or not note.usable():
        return reply.strip(), None
    return reply.strip(), note
