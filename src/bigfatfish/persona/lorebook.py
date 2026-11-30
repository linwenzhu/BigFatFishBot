from dataclasses import dataclass

from .config import Persona

AUTHOR_RULE_SECTIONS = {"emotion", "memory", "story", "scenes", "social"}


@dataclass(frozen=True)
class LoreField:
    field_id: str
    source: str
    label: str
    text: str


def lorebook(persona: Persona) -> list[LoreField]:
    visible = [
        LoreField(f"knowledge.{key}", f"knowledge.{key}", label, item.text)
        for key, item in persona.knowledge.items()
        for label in ["公开知识" if item.visibility == "public" else "角色已知"]
    ]
    if persona.roleplay:
        return visible
    if persona.source:
        source = persona.source
        eligible = set(source.lorebook_refs) or {
            field.field_id for field in source.fields if field.section != "engineering"
        }
        return visible + [
            LoreField(field.field_id, field.ref, field.label, field.value.strip())
            for field in source.fields
            if field.field_id in eligible
        ]
    static = [
        LoreField(f"{section}.{key}", f"{section}.{key}", fact.label, fact.text)
        for section, configured in persona.profile.items()
        for key, fact in configured.items()
        if fact.text
    ]
    if persona.core:
        static.append(LoreField("core", "core", "核心设定", persona.core))
    if persona.voice:
        static.append(LoreField("voice", "voice", "语言风格", persona.voice))
    return static + visible


def coverage(persona: Persona) -> list[dict]:
    if not persona.source:
        return []
    source = persona.source
    fixed = set() if persona.roleplay else set(source.core_refs + source.voice_refs)
    indexed = {field.field_id for field in lorebook(persona)}
    verified = set(source.rule_refs.values())
    records = []
    for field in source.fields:
        paths = []
        if field.field_id in fixed or (
            not persona.roleplay
            and field.section in {"values", "boundaries"}
            and field.priority == "core"
        ):
            paths.append("fixed")
        if field.field_id in indexed:
            paths.append("retrieval")
        if field.ref in verified:
            paths.append("behavior_rule")
        elif field.section in AUTHOR_RULE_SECTIONS:
            paths.append("review")
        if field.section == "engineering":
            paths.append("engineering")
        records.append({"id": field.field_id, "source": field.ref, "paths": paths})
    for entry in source.examples:
        for key, cell in entry.cells.items():
            paths = (
                ["example"]
                if not persona.roleplay
                and (key != "note" or {"reply", "avoid"} & entry.cells.keys())
                else ["review"]
            )
            records.append(
                {"id": f"example.{cell}.{key}", "source": f"{entry.sheet}!{cell}", "paths": paths}
            )
    return records
