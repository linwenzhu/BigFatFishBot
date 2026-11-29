from pydantic import Field

from .config import (
    Config,
    EmotionRules,
    Identifier,
    Name,
    Persona,
    RelationshipRules,
    StoryRules,
    normalize_phrase,
)


class EmotionState(Config):
    mood: Name
    intensity: int = Field(0, ge=0, le=100)
    since: int = Field(0, ge=0)


class EmotionEngine:
    def __init__(self, rules: EmotionRules) -> None:
        self.rules = rules

    def effective(self, state: EmotionState | None, now: int) -> EmotionState:
        if state is None or state.mood not in self.rules.types:
            return EmotionState(mood=self.rules.initial)
        elapsed = max(0, now - state.since - self.rules.hold_seconds)
        remaining = max(0, self.rules.recovery_seconds - elapsed)
        intensity = round(state.intensity * remaining / self.rules.recovery_seconds)
        if intensity == 0:
            return EmotionState(mood=self.rules.initial)
        return state.model_copy(update={"intensity": intensity})

    def advance(self, state: EmotionState | None, text: str, now: int) -> EmotionState:
        current = self.effective(state, now)
        phrase = normalize_phrase(text)
        if phrase:
            for trigger in self.rules.triggers:
                if phrase not in {normalize_phrase(value) for value in trigger.phrases}:
                    continue
                intensity = current.intensity if trigger.emotion == current.mood else 0
                intensity = max(intensity, min(trigger.intensity, intensity + self.rules.max_step))
                return EmotionState(mood=trigger.emotion, intensity=intensity, since=now)
        # Retain the original reference point so reads cannot extend the hold time.
        return state if state is not None and current.intensity else current


class RelationshipState(Config):
    stage: Name
    familiarity: int = Field(0, ge=0, le=100)
    trust: int = Field(0, ge=0, le=100)
    used_rules: list[Identifier] = Field(default_factory=list, max_length=48)


class RelationshipEngine:
    def __init__(self, rules: RelationshipRules) -> None:
        self.rules = rules

    def advance(self, state: RelationshipState | None, text: str) -> RelationshipState:
        if state is None or state.stage not in self.rules.stages:
            state = RelationshipState(
                stage=self.rules.initial,
                familiarity=self.rules.initial_familiarity,
                trust=self.rules.initial_trust,
            )
        active = {rule.id for rule in self.rules.transitions}
        used = [key for key in state.used_rules if key in active]
        phrase = normalize_phrase(text)
        for rule in self.rules.transitions:
            if (
                state.stage == rule.from_stage
                and rule.id not in used
                and phrase
                and any(phrase == normalize_phrase(value) for value in rule.phrases)
            ):
                return RelationshipState(
                    stage=rule.to_stage,
                    familiarity=max(0, min(100, state.familiarity + rule.familiarity_delta)),
                    trust=max(0, min(100, state.trust + rule.trust_delta)),
                    used_rules=[*used, rule.id],
                )
        return state.model_copy(update={"used_rules": used})


class StoryState(Config):
    stage: Name


class StoryEngine:
    def __init__(self, rules: StoryRules) -> None:
        self.rules = rules

    def advance(self, state: StoryState | None, text: str) -> StoryState:
        stage = state.stage if state and state.stage in self.rules.stages else self.rules.initial
        phrase = normalize_phrase(text)
        for rule in self.rules.transitions:
            if (
                rule.from_stage == stage
                and phrase
                and any(phrase == normalize_phrase(value) for value in rule.phrases)
            ):
                return StoryState(stage=rule.to_stage)
        return StoryState(stage=stage)


class PersonaState(Config):
    emotion: EmotionState | None = None
    relationship: RelationshipState | None = None
    story: StoryState | None = None

    def advance(self, persona: Persona, text: str, now: int) -> "PersonaState":
        return PersonaState(
            emotion=EmotionEngine(persona.emotion).advance(self.emotion, text, now),
            relationship=RelationshipEngine(persona.relationship).advance(self.relationship, text),
            story=StoryEngine(persona.story).advance(self.story, text),
        )

    def prompt_data(self, persona: Persona, now: int) -> dict[str, str | int]:
        data = {}
        if self.emotion and (persona.emotion.triggers or persona.emotion.types != ["平静"]):
            current = EmotionEngine(persona.emotion).effective(self.emotion, now)
            data |= {"情绪": current.mood, "情绪强度": current.intensity}
        if self.relationship and (
            len(persona.relationship.stages) > 1
            or persona.relationship.initial != "初识"
            or persona.relationship.initial_trust
            or persona.relationship.initial_familiarity
            or persona.relationship.transitions
        ):
            data |= {
                "关系阶段": self.relationship.stage,
                "熟悉程度": self.relationship.familiarity,
                "信任程度": self.relationship.trust,
            }
        if self.story and (persona.story.transitions or persona.story.initial != "起点"):
            data["剧情阶段"] = self.story.stage
        return data
