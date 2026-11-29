import hashlib
import json
import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, ValidationError, model_validator

from .config import (
    Config,
    EmotionRule,
    Name,
    Persona,
    PersonaSource,
    RelationshipEventRule,
    RelationshipRule,
    SceneRule,
    SourceField,
    event_for_cue,
    validation_messages,
)
from .lorebook import coverage
from .registry import MAX_CONFIG_BYTES
from .style import compile_style
from .workbook import export_new, import_workbook

DRAFT_BYTES = 5 * 1024 * 1024
CORE_KEYS = {
    "identity": ("name", "tagline", "invariants", "purpose", "signature"),
    "personality": ("traits", "core_traits", "thinking"),
}
VOICE_KEYS = ("voice_summary", "register", "self_pronoun", "sentence_length", "tone", "rhythm")
CONDITION = re.compile(r"(?:当|如果|若|每当)(?P<cue>[^。；;\n]{2,100}?)(?:时|后|，|,)[，,：:\s]*")
TIME = r"([0-9]{1,5})\s*(秒钟?|分钟?|小时)"


class Timing(Config):
    hold_seconds: int | None = Field(None, ge=0, le=86400)
    recovery_seconds: int | None = Field(None, ge=30, le=604800)


class MoodSet(Config):
    initial: Name | None = None
    moods: list[Name] = Field(default_factory=list, max_length=32)


class Stages(Config):
    stages: list[Name] = Field(min_length=1, max_length=24)


class Proposal(Config):
    id: str
    source_ref: str
    evidence: str
    rule: (
        SceneRule
        | EmotionRule
        | RelationshipRule
        | RelationshipEventRule
        | Timing
        | MoodSet
        | Stages
    )

    @model_validator(mode="after")
    def evidence_required(self):
        if not self.id or not self.evidence.strip():
            raise ValueError("建议缺少来源证据")
        return self


class Draft(Config):
    draft_version: Literal[1] = 1
    persona: Persona
    proposals: Annotated[list[Proposal], Field(max_length=160)]
    missing: list[str]
    conflicts: list[str]
    unresolved: list[str]

    @model_validator(mode="after")
    def evidence_matches(self):
        if self.persona.source is None:
            raise ValueError("编译草稿须有 Excel 溯源")
        originals = {field.ref: field.value for field in self.persona.source.fields}
        ids = {item.id for item in self.proposals}
        if len(ids) != len(self.proposals) or any(
            item.evidence not in originals.get(item.source_ref, "") for item in self.proposals
        ):
            raise ValueError("建议 ID 重复或原始单元格证据不符")
        return self


def _cue(text: str) -> str:
    quoted = re.search(r"[“「「\"]([^”」\"]{1,80})[”」\"]", text)
    return quoted[1] if quoted else text.strip(" ，,：:")[:80]


def _seconds(text: str, prefix: str) -> int | None:
    match = re.search(prefix + r"\s*" + TIME, text)
    if not match:
        return None
    multiplier = 3600 if match[2] == "小时" else 60 if match[2].startswith("分") else 1
    return int(match[1]) * multiplier


def _proposal(field: SourceField, sense: str, quote: str, rule) -> Proposal:
    key = hashlib.sha256(f"{field.field_id}/{sense}/{quote}".encode()).hexdigest()[:12]
    return Proposal(id=f"{sense}-{key}", source_ref=field.ref, evidence=quote, rule=rule)


def _rules(field: SourceField) -> list[Proposal]:
    value = field.value.strip()
    if field.field_id == "emotion.default_mood" and re.fullmatch(r"[\w-]{1,24}", value):
        return [_proposal(field, "mood", value, MoodSet(initial=value))]
    if field.field_id in {"emotion.emotion_set", "social.stages"}:
        labels = [item.strip() for item in re.split(r"→|、|,|，|\n", value)]
        if labels and all(re.fullmatch(r"[\w-]{1,24}", label) for label in labels):
            rule = MoodSet(moods=labels) if field.section == "emotion" else Stages(stages=labels)
            return [_proposal(field, "labels", value, rule)]
    proposals = []
    for sentence in re.split(r"[。；;\n]", field.value):
        text = sentence.strip()
        cue = CONDITION.search(text)
        premise = _cue(cue["cue"]) if cue else ""
        effect = text[cue.end() :].strip() if cue else ""
        if field.section == "scenes" and premise and effect:
            proposals.append(
                _proposal(field, "scene", text, SceneRule(keywords=[premise], behavior=effect))
            )
        if field.section == "emotion":
            mood = re.search(
                r"(?:情绪(?:转为|变为|是|为)?|变得|感到)\s*[“「]?([^，,、 ”」：:\d]{1,12})", effect
            )
            if premise and mood:
                level = re.search(r"强度\s*(\d{1,3})", text)
                proposals.append(
                    _proposal(
                        field,
                        "emotion",
                        text,
                        EmotionRule(
                            phrases=[premise],
                            event=event_for_cue(premise),
                            emotion=mood[1],
                            intensity=int(level[1]) if level else 20,
                        ),
                    )
                )
            hold = _seconds(text, r"(?:保持|持续)")
            recovery = _seconds(text, r"(?:恢复(?:需|用时)?|衰减(?:需|用时)?)")
            if hold is not None or recovery is not None:
                proposals.append(
                    _proposal(
                        field, "timing", text, Timing(hold_seconds=hold, recovery_seconds=recovery)
                    )
                )
        if field.section == "social" and premise:
            transition = re.search(
                r"从\s*[“「]?([^，, ”」]{1,20}?)[”」]?\s*(?:转为|进入|回到|恢复到|到)\s*[“「]?([^，, ”」]{1,20})",
                effect,
            )
            if transition:
                old, new = transition.groups()
                key = hashlib.sha256(f"{field.field_id}/{text}".encode()).hexdigest()[:12]
                event = (
                    event_for_cue(premise)
                    if not any(char in cue["cue"] for char in '“「"')
                    else None
                )
                if event:
                    item = RelationshipEventRule(
                        id=f"r-{key}", event=event, from_stage=old, to_stage=new
                    )
                else:
                    item = RelationshipRule(
                        id=f"r-{key}", phrases=[premise], from_stage=old, to_stage=new
                    )
                proposals.append(_proposal(field, "relation", text, item))

    return proposals


def _conflicts(sources: list[SourceField]) -> list[str]:
    outcomes = {}
    conflicts = set()
    for field in sources:
        for sentence in re.split(r"[。；;\n]", field.value):
            match = re.match(r"\s*(必须|总是|禁止|从不|绝不)\s*([^，,]{2,32})\s*$", sentence)
            if not match:
                continue
            positive = match[1] in {"必须", "总是"}
            key = re.sub(r"\s+", "", match[2])
            peer = outcomes.get((key, not positive))
            if peer is not None:
                conflicts.add(f"相同动作包含相反硬性要求 · {peer} / {field.ref}")
            outcomes[(key, positive)] = field.ref
    return sorted(conflicts)


def compile_workbook(path: Path, *, previous: Path | None = None) -> Draft:
    report = import_workbook(path, previous=previous, legacy_rules=False)
    if report.errors:
        raise ValueError("；".join(report.errors))
    assert report.persona is not None
    fields = report.source_fields
    core = [
        field.field_id
        for field in fields
        if field.key in CORE_KEYS.get(field.section, ())
        or (field.section in {"identity", "personality"} and field.priority == "core")
    ]
    voice = [
        field.field_id
        for field in fields
        if field.section == "language" and (field.key in VOICE_KEYS or field.priority == "core")
    ]
    source = PersonaSource(
        fields=fields,
        examples=report.source_examples,
        core_refs=core[:36],
        voice_refs=voice[:36],
        lorebook_refs=[field.field_id for field in fields if field.section != "engineering"],
    )
    missing = [
        label
        for label, found in (
            ("核心人格", any(key != "identity.name" for key in core)),
            ("核心语言风格", bool(voice)),
            ("价值观或边界", any(f.section in {"values", "boundaries"} for f in fields)),
            ("作者对话样例", bool(report.dialogue)),
        )
        if not found
    ]
    unresolved = []
    proposals = []
    for field in fields:
        if field.section not in {"emotion", "social", "scenes"}:
            continue
        try:
            found = _rules(field)
        except ValidationError:
            unresolved.append(f"{field.ref} 的规则参数超出程序范围，需人工确认")
            continue
        proposals.extend(found)
        if not found:
            unresolved.append(f"{field.ref} 保留原文，未识别出可执行规则")
    return Draft(
        persona=report.persona.model_copy(
            update={"source": source, "reply_style": compile_style(fields), "state_mode": "context"}
        ),
        proposals=proposals,
        missing=missing,
        conflicts=_conflicts(fields),
        unresolved=unresolved,
    )


def approve(draft: Draft, accepted: set[str]) -> Persona:
    if draft.conflicts:
        raise ValueError("请先在源工作簿解决冲突，再重新编译")
    known = {item.id for item in draft.proposals}
    if accepted - known:
        raise ValueError("批准项包含未知建议 ID")
    role = draft.persona
    data = role.model_dump()
    turns = []
    events = []
    timings = {}
    stages = []
    locations = {}
    for item in draft.proposals:
        if item.id not in accepted:
            continue
        rule = item.rule
        if isinstance(rule, SceneRule):
            locations[f"scenes.{len(data['scenes'])}"] = item.source_ref
            data["scenes"].append(rule.model_dump())
        elif isinstance(rule, EmotionRule):
            if rule.emotion not in data["emotion"]["types"]:
                data["emotion"]["types"].append(rule.emotion)
            locations[f"emotion.triggers.{len(data['emotion']['triggers'])}"] = item.source_ref
            data["emotion"]["triggers"].append(rule.model_dump())
        elif isinstance(rule, RelationshipEventRule):
            locations[f"relationship.events.{len(events)}"] = item.source_ref
            events.append(rule)
        elif isinstance(rule, RelationshipRule):
            locations[f"relationship.transitions.{len(turns)}"] = item.source_ref
            turns.append(rule)
        elif isinstance(rule, Stages):
            stages = rule.stages
        elif isinstance(rule, MoodSet):
            for mood in [rule.initial, *rule.moods]:
                if mood and mood not in data["emotion"]["types"]:
                    data["emotion"]["types"].append(mood)
            if rule.initial:
                data["emotion"]["initial"] = rule.initial
        else:
            for key, val in rule.model_dump(exclude_none=True).items():
                if key in timings and timings[key] != val:
                    raise ValueError("已选情绪时长建议互相冲突")
                timings[key] = val
    data["emotion"].update(timings)
    if (turns or events) and not stages:
        raise ValueError("关系转换需同时审核作者填写的阶段及顺序")
    if stages:
        data["relationship"].update(
            initial=stages[0],
            stages=stages,
            transitions=[rule.model_dump() for rule in turns],
            events=[rule.model_dump() for rule in events],
        )
    data["source"]["rule_refs"] = locations
    return Persona.model_validate(data)


def _write(path: Path, result: Config, limit: int) -> None:
    content = result.model_dump_json(indent=2, exclude_defaults=True) + "\n"
    if len(content.encode()) > limit:
        raise ValueError("输出超过文件大小上限，源工作簿保持完整")
    export_new(path, content)


def compile_command(path: Path, draft: Path, previous: Path | None) -> int:
    result = compile_workbook(path, previous=previous)
    _write(draft, result, DRAFT_BYTES)
    print(
        json.dumps(
            {
                "fields": len(result.persona.source.fields),
                "proposals": [p.id for p in result.proposals],
                "missing": result.missing,
                "conflicts": result.conflicts,
                "unresolved": result.unresolved,
                "coverage": coverage(result.persona),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def review_command(path: Path, output: Path, ids: list[str], approved: bool) -> int:
    if not approved:
        raise ValueError("请审查草稿后用 --approve 确认发布人审")
    with path.open("rb") as stream:
        data = stream.read(DRAFT_BYTES + 1)
    if len(data) > DRAFT_BYTES:
        raise ValueError("草稿超过 5 MiB")
    try:
        draft = Draft.model_validate_json(data)
        accepted = {item.id for item in draft.proposals} if ids == ["all"] else set(ids)
        role = approve(draft, accepted)
        _write(output, role, MAX_CONFIG_BYTES)
        print(json.dumps({"coverage": coverage(role)}, ensure_ascii=False, indent=2))
    except ValidationError as error:
        raise ValueError("；".join(validation_messages(error))) from None
    return 0
