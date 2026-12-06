"""Immutable, Core-filtered context for conversation engines."""

from dataclasses import dataclass

from .temporal import TemporalContext


@dataclass(frozen=True)
class ExampleSnapshot:
    identifier: str
    fixed: bool
    turns: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class KnowledgeSnapshot:
    identifier: str
    cues: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class PersonaSnapshot:
    name: str
    core: str
    voice: str
    relationship: str
    scenario: str
    reminder: str
    principles: tuple[str, ...]
    examples: tuple[ExampleSnapshot, ...]
    knowledge: tuple[KnowledgeSnapshot, ...]
    skill: str = ""
    scene_note: str = ""


@dataclass(frozen=True)
class ConversationContext:
    persona: PersonaSnapshot
    history: tuple[tuple[int, str, str], ...]
    memory: tuple[tuple[int, str, str, str], ...]
    evidence: tuple[str, ...]
    state_json: str
    prior_tool_dialogue: tuple[tuple[str, str, int], ...]
    rules: str
    state_instructions: str
    tool_followup: bool
    prompt: str = ""
    world_info: bool = True
    dynamic_examples: bool = True
    context_tokens: int = 16_000
    temporal: TemporalContext | None = None


@dataclass(frozen=True)
class TurnLimits:
    requests: int = 2
    tokens: int = 80_000
    cost_micros: int = 50_000


def snapshot(persona, text, history, protected):
    from .persona.prompt import dialogue_examples

    layout = persona.roleplay
    examples = []
    if layout:
        fixed, dynamic = dialogue_examples(layout, text, history)
        chosen = {row.source.rsplit(".", 1)[-1] for row in fixed + dynamic}
        for is_fixed, group in ((True, layout.fixed_examples), (False, layout.dynamic_examples)):
            for example in group:
                turns = tuple((turn.user, turn.reply) for turn in example.turns)
                if example.id in chosen and all(not protected(q + a) for q, a in turns):
                    examples.append(ExampleSnapshot(example.id, is_fixed, turns))

    knowledge = []
    for key, row in persona.knowledge.items():
        if protected(row.text):
            continue
        cues = tuple(
            dict.fromkeys(
                cue
                for topic, synonyms in persona.retrieval_aliases.items()
                if topic in row.text or any(synonym in row.text for synonym in synonyms)
                for cue in (topic, *synonyms)
            )
        )
        knowledge.append(KnowledgeSnapshot(key, (key, *cues), row.text))
    principles = tuple(
        fact.text
        for name in ("values", "boundaries")
        for fact in persona.profile.get(name, {}).values()
        if fact.text
        and (name == "boundaries" or fact.priority == "core")
        and not protected(fact.text)
    )
    shaped = PersonaSnapshot(
        persona.name,
        persona.core,
        persona.voice,
        layout.relationship if layout else "",
        layout.scenario if layout else "",
        layout.reminder if layout else "",
        principles,
        tuple(examples),
        tuple(knowledge),
    )
    if persona.skill:
        from .persona.taffy_skill import project

        return project(shaped, persona.skill, text, history)
    return shaped
