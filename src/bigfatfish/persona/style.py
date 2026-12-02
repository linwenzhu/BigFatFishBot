import asyncio
import logging
import re
from pathlib import Path
from random import uniform

from pydantic import Field, RootModel

from ..files import atomic_write, private_dir, read_private
from ..messages import sentence_chunks, split_text
from .config import DeliveryStyle, Persona, ReplyStyle, SourceField

log = logging.getLogger(__name__)
EMOJI = re.compile(
    r"[\U0001f1e6-\U0001f1ff\U0001f300-\U0001faff\u2600-\u26ff\u2700-\u27bf][\ufe0f\u200d]?"
)
EXACT_REPLY = re.compile(r"逐字|原样|代码|代码块|正则|JSON|表格|Markdown", re.IGNORECASE)
SUBSTANTIAL = re.compile(r"详细|一步一步|解释原理|深入|完整|比较|示例|怎么做")
PLAY_SCENE = re.compile(
    r"(?:一起|开始|来|继续).{0,6}(?:演一段|扮演|演戏|演场景|写剧本)|(?:进入|切换到).{0,5}(?:演绎|角色扮演|虚构场景)"
)
LEADING_DIRECTION = re.compile(r"(?m)^[ \t]*(?:（[^（）\n]{1,180}）|\([^()\n]{1,180}\))[ \t]*")


class DeliveryOverrides(RootModel):
    root: dict[str, DeliveryStyle] = Field(default_factory=dict, max_length=64)


def delivery_overrides(path: Path, *, strict: bool = False) -> DeliveryOverrides:
    try:
        return DeliveryOverrides.model_validate_json(read_private(path, limit=16_385))
    except FileNotFoundError:
        return DeliveryOverrides()
    except (ValueError, OSError):
        if strict:
            raise
        log.warning("reply_delivery_config_invalid")
        return DeliveryOverrides()


def save_delivery_override(path: Path, persona: str, preferences: DeliveryStyle) -> None:
    entries = delivery_overrides(path, strict=True).root | {persona: preferences}
    private_dir(path.parent)
    atomic_write(path, DeliveryOverrides(entries).model_dump_json())


def effective_style(persona: Persona, path: Path) -> ReplyStyle:
    style = persona.reply_style
    override = delivery_overrides(path).root.get(persona.id) if persona.id != "default" else None
    return style.model_copy(update=override.model_dump()) if override is not None else style


def chat_length_instruction(style: ReplyStyle, text: str) -> str:
    if style.length == "detailed" or SUBSTANTIAL.search(text) or EXACT_REPLY.search(text):
        return ""
    if style.layout != "sentence" and style.length != "brief":
        return ""
    return (
        "私人聊天优先用一到三个自然短句，一句能说清就一句。普通闲聊通常约二十到八十字，"
        "按语境浮动。别复述对方，也无需每次解释、总结或提问。技术、严肃话题或明确要求时可以展开。"
    )


async def wait_for_bubble(style: DeliveryStyle) -> None:
    if style.layout == "sentence" and style.delay_max:
        await asyncio.sleep(uniform(style.delay_min, style.delay_max))


def compile_style(fields: list[SourceField]) -> ReplyStyle:
    content = {item.key: item.value.strip() for item in fields if item.section == "language"}
    options = {}
    cadence = content.get("sentence", "")
    if "短句" in cadence:
        options["cadence"] = "short"
    elif "长句" in cadence:
        options["cadence"] = "flowing"
    if "分段" in content.get("bubble_style", "") and "不分段" not in content["bubble_style"]:
        options["layout"] = "natural"
    emoji = content.get("emoji", "")
    if any(phrase in emoji for phrase in ("不用", "不使用", "禁止")):
        options["emojis"] = "none"
    elif "少" in emoji or "偶尔" in emoji:
        options["emojis"] = "sparse"
    if 0 < len(content.get("punctuation", "")) <= 200:
        options["punctuation"] = content["punctuation"]
    length = content.get("reply_length", "")
    if "简短" in length:
        options["length"] = "brief"
    elif "详细" in length and "按需" not in length:
        options["length"] = "detailed"
    count = content.get("question_rate", "")
    if "不反问" in count or "不追问" in count:
        options["followup"] = "avoid"
    elif "必要" in count:
        options["followup"] = "useful"
    if "默认无动作旁白" in content.get("action_tags", ""):
        options["explicit_stage_directions"] = True
    found = re.findall(r"[“「]([^”」]{1,80})[”」]", content.get("catchphrases", ""))
    if found:
        options["catchphrases"] = list(dict.fromkeys(found))[:10]
    return ReplyStyle.model_validate(options)


def recurring(style: ReplyStyle, history: list[tuple[int, str, str]]) -> set[str]:
    recent = history[-style.catchphrase_interval :]
    return {
        phrase for phrase in style.catchphrases if any(phrase in answer for _, _, answer in recent)
    }


def style_instruction(style: ReplyStyle, text: str, history: list[tuple[int, str, str]]) -> str:
    if not style.model_fields_set:
        return ""
    instructions = []
    cadence = {"short": "以短句为主。", "flowing": "可用连贯长句，注意自然停顿。"}
    if style.cadence in cadence:
        instructions.append(cadence[style.cadence])
    adaptive = style.length != "detailed" and not SUBSTANTIAL.search(text)
    if adaptive and style.layout != "sentence":
        instructions.append("日常话题先直接回应，用一到三句。复杂问题可按需要展开。")
    if style.layout == "natural":
        instructions.append("在话题转折处用空行自然分段，避免逐句拆段。")
    if style.emojis != "free":
        instructions.append(
            "不用表情。" if style.emojis == "none" else "表情仅在对语气有帮助时少量使用。"
        )
    if style.punctuation:
        instructions.append("标点习惯：" + style.punctuation)
    if style.followup == "avoid":
        instructions.append("日常回应不用反问结尾，缺少必要信息时可澄清。")
    elif style.followup == "useful":
        instructions.append("只有确实能推进话题时才问一个追问。")
    if style.light_markdown and not EXACT_REPLY.search(text):
        instructions.append("普通闲聊用纯文本，避免标题、分隔线和机械总结。")
    if style.explicit_stage_directions and not PLAY_SCENE.search(text):
        instructions.append("这轮是微信消息。开头和正文都用实际会打出的文字，省下动作旁白。")
    if style.avoid_repetition:
        instructions.append("避免复述用户刚说的话、重复上轮起承转合或机械总结。")
    unavailable = recurring(style, history)
    if available := [phrase for phrase in style.catchphrases if phrase not in unavailable]:
        instructions.append("合适时最多用一次口头禅：" + "、".join(available))
    if unavailable:
        instructions.append("近期已用过，暂缓再用：" + "、".join(sorted(unavailable)))
    return "".join(instructions)


def shape_reply(
    reply: str, style: ReplyStyle, text: str, history: list[tuple[int, str, str]]
) -> str:
    if EXACT_REPLY.search(text) or "```" in reply:
        return reply
    if style.explicit_stage_directions and not PLAY_SCENE.search(text):
        plain = LEADING_DIRECTION.sub("", reply).strip()
        if plain:
            reply = plain
    if style.emojis == "none":
        cleaned = EMOJI.sub("", reply).strip()
        if cleaned:
            reply = cleaned
    # Only remove a standalone catchphrase. Mentioned or quoted content stays intact.
    used = recurring(style, history)
    rows = []
    for line in reply.split("\n"):
        bare = line.strip().rstrip("。！!？? ").strip()
        if bare in style.catchphrases:
            if bare in used:
                continue
            used.add(bare)
        rows.append(line)
    return "\n".join(rows).strip() or reply


def bubbles(reply: str, style: ReplyStyle | None, byte_limit: int, part_limit: int) -> list[str]:
    if style and style.layout == "sentence":
        return sentence_chunks(reply, byte_limit, min(part_limit, style.max_bubbles))
    if style and style.layout == "natural" and "```" not in reply:
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", reply) if part.strip()]
        maximum = min(part_limit, style.max_bubbles)
        if len(paragraphs) > maximum:
            paragraphs = paragraphs[: maximum - 1] + ["\n\n".join(paragraphs[maximum - 1 :])]
        if paragraphs and all(len(part.encode()) <= byte_limit for part in paragraphs):
            return paragraphs
    return split_text(reply, byte_limit, part_limit)
