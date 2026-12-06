import json
import re
from pathlib import Path

from bigfatfish.persona.config import Persona
from bigfatfish.persona.registry import PersonaRegistry

from .cases import Role

ROOT = Path(__file__).resolve().parents[2]
CARD_FILES = {
    "vera": ROOT / "characters/vera/versions/v6/shen_jianwei.json",
    "taffy": ROOT / "characters/taffy/ace_taffy.json",
}
VERA_PEER_MARKERS = re.compile(r"林照晚|照晚|LUMI|晚晚|妹妹|见微姐|姐姐", re.IGNORECASE)
VERA_PEER_ADDRESS = "平时用照晚，工作叫LUMI，姐姐是顺口时的自称。"
SHARED_BOUNDARY = (
    "保持一对一私聊。只处理本次提供的资料和历史；不假定未知秘密，"
    "不虚构用户行动、心理、真实关系或已经发生的共同经历。"
)


def original(role: Role) -> Persona:
    path = CARD_FILES.get(role)
    if path is not None:
        return Persona.model_validate_json(path.read_bytes())
    persona = PersonaRegistry(None, "").get("default")
    assert persona is not None
    return persona


def convert(persona: Persona, *, fictional_peer: str | None = None, examples_for=None) -> dict:
    layout = persona.roleplay
    is_vera = persona.id == "shen_jianwei"
    general_voice = (
        persona.voice.removesuffix(VERA_PEER_ADDRESS).strip() if is_vera else persona.voice
    )
    peer_voice = VERA_PEER_ADDRESS if is_vera and persona.voice.endswith(VERA_PEER_ADDRESS) else ""
    explicit_peer = not is_vera or fictional_peer == "lin_zhaowan"
    voice = general_voice + (peer_voice if explicit_peer else "")
    relationship = layout.relationship if layout and explicit_peer else ""
    scenario = layout.scenario if layout and explicit_peer else "当前是一对一私聊。"
    reminder = layout.reminder if layout and explicit_peer else ""
    examples = layout.fixed_examples + layout.dynamic_examples if layout and explicit_peer else []
    if examples_for and layout and explicit_peer:
        from bigfatfish.persona.prompt import dialogue_examples

        history = [(i, user, reply) for i, (user, reply) in enumerate(examples_for.history, 1)]
        fixed, dynamic = dialogue_examples(layout, examples_for.user, history)
        selected = [entry.source.rsplit(".", 1)[-1] for entry in fixed + dynamic]
        index = {example.id: example for example in examples}
        examples = [index[key] for key in selected]
    turns = [
        "<START>\n"
        + "\n".join(
            f"{{{{user}}}}: {turn.user}\n{{{{char}}}}: {turn.reply}" for turn in sample.turns
        )
        for sample in examples
    ]
    principles = [
        f"{fact.label}：{fact.text}"
        for section in ("values", "boundaries")
        for fact in persona.profile.get(section, {}).values()
        if fact.priority == "core" and fact.text
    ]
    knowledge = [
        {"id": key, "visibility": row.visibility, "text": row.text}
        for key, row in persona.knowledge.items()
    ]
    if not explicit_peer:
        principles = [line for line in principles if not VERA_PEER_MARKERS.search(line)]
        knowledge = [
            row for row in knowledge if not VERA_PEER_MARKERS.search(row["id"] + " " + row["text"])
        ]
    example_text = "\n\n".join(turns)
    data = {
        "name": persona.name,
        "description": persona.core,
        "personality": voice,
        "scenario": "\n".join(filter(None, (relationship, scenario))),
        "first_mes": "",
        "mes_example": example_text,
        "creator_notes": "D11 synthetic-only laboratory transfer",
        "system_prompt": SHARED_BOUNDARY,
        "post_history_instructions": reminder,
        "alternate_greetings": [],
        "tags": ["d11-lab"],
        "creator": "BigFatFishBot D11",
        "character_version": str(persona.version),
        "extensions": {"bff_persona_id": persona.id, "bff_finite_view": persona.finite_view},
        "character_book": {
            "name": f"{persona.id} (role-visible only)",
            "entries": [
                {
                    "id": index,
                    "name": row["id"],
                    "keys": [row["id"]],
                    "content": row["text"],
                    "enabled": True,
                    "insertion_order": index,
                    "case_sensitive": False,
                    "priority": 10,
                    "extensions": {"bff_visibility": row["visibility"]},
                }
                for index, row in enumerate(knowledge)
            ],
        },
    }
    if principles:
        data["system_prompt"] += "\n" + "\n".join(principles)
    visible = {
        "id": persona.id,
        "version": persona.version,
        "name": persona.name,
        "character": persona.core,
        "voice": voice,
        "relationship": relationship,
        "scenario": scenario,
        "reminder": reminder,
        "principles": principles,
        "boundary": SHARED_BOUNDARY,
        "knowledge": knowledge,
        "examples": [example.model_dump() for example in examples],
        "finite_view": persona.finite_view,
    }
    summary = "\n".join(filter(None, (persona.core, relationship, scenario, SHARED_BOUNDARY)))
    converted = {
        "visible": visible,
        "card-v2": {"spec": "chara_card_v2", "spec_version": "2.0", "data": data},
        "card-v3": {
            "spec": "chara_card_v3",
            "spec_version": "3.0",
            "data": data | {"group_only_greetings": []},
        },
        "maibot": {
            "personality": {
                "personality": summary,
                "reply_style": voice,
                "behavior_style": summary,
            },
            "chat": {"reply_style": {"private_chat_prompts": scenario + "\n" + reminder}},
            "metadata": {
                "id": persona.id,
                "version": persona.version,
                "knowledge": knowledge,
                "examples": visible["examples"],
                "principles": principles,
            },
        },
        "sparkcore": {
            "name": persona.name,
            "persona": summary,
            "speakingStyle": voice,
            "relationship": relationship,
            "examples": visible["examples"],
            "knowledge": knowledge,
        },
    }
    if not explicit_peer and VERA_PEER_MARKERS.search(json.dumps(converted, ensure_ascii=False)):
        raise ValueError("VERA 通用角色卡包含未归类的专属称呼")
    return converted


def export(directory: Path, *, vera_peer: str | None = None) -> None:
    directory.mkdir(mode=0o700)
    for role in ("default", "vera", "taffy"):
        scoped = vera_peer if role == "vera" else None
        for target, data in convert(original(role), fictional_peer=scoped).items():
            (directory / f"{role}-{target}.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
