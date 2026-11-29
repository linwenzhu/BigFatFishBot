import hashlib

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
from .dialogue import Interaction


class EmotionState(Config):
    mood: Name
    intensity: int = Field(0, ge=0, le=100)
    since: int = Field(0, ge=0)
    trigger: str | None = Field(None, max_length=30)
    secondary: Name | None = None
    secondary_intensity: int = Field(0, ge=0, le=30)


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
        return state.model_copy(
            update={
                "intensity": intensity,
                "secondary_intensity": (
                    round(state.secondary_intensity * remaining / self.rules.recovery_seconds)
                    if state.secondary in self.rules.types
                    else 0
                ),
            }
        )

    def suggest(
        self,
        state: EmotionState,
        hint: Interaction,
        now: int,
    ) -> EmotionState:
        current = self.effective(state, now)
        if state.since and (
            state.since == now or now - state.since < min(20, self.rules.hold_seconds)
        ):
            return state
        rule = next((rule for rule in self.rules.triggers if rule.event == hint.event), None)
        if rule is None:
            return state
        base = current.intensity if rule.emotion == current.mood else 0
        desired = min(
            rule.intensity, hint.intensity if hint.intensity is not None else rule.intensity
        )
        intensity = min(base + self.rules.max_step, max(base - self.rules.max_step, desired))
        if not intensity:
            return state
        secondary = (
            hint.secondary
            if (hint.secondary in self.rules.types and hint.secondary != rule.emotion)
            else None
        )
        return EmotionState(
            mood=rule.emotion,
            intensity=intensity,
            since=now,
            trigger=hint.event,
            secondary=secondary,
            secondary_intensity=min(intensity // 2, 15) if secondary else 0,
        )

    def advance(self, state: EmotionState | None, text: str, now: int) -> EmotionState:
        current = self.effective(state, now)
        phrase = normalize_phrase(text)
        if phrase:
            for trigger in self.rules.triggers:
                if phrase not in {normalize_phrase(value) for value in trigger.phrases}:
                    continue
                intensity = current.intensity if trigger.emotion == current.mood else 0
                intensity = max(intensity, min(trigger.intensity, intensity + self.rules.max_step))
                return EmotionState(
                    mood=trigger.emotion,
                    intensity=intensity,
                    since=now,
                    trigger="configured_phrase",
                )
        # Retain the original reference point so reads cannot extend the hold time.
        return state if state is not None and current.intensity else current


class EventProgress(Config):
    rule_fingerprint: str = ""
    count: int = Field(0, ge=0, le=100)
    last: int = Field(0, ge=0)
    fingerprints: list[str] = Field(default_factory=list, max_length=10)


class RelationshipState(Config):
    stage: Name
    familiarity: int = Field(0, ge=0, le=100)
    trust: int = Field(0, ge=0, le=100)
    comfort: int = Field(0, ge=0, le=100)
    address: Name | None = None
    progress: dict[Identifier, EventProgress] = Field(default_factory=dict, max_length=32)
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
                comfort=self.rules.initial_comfort,
                address=self.rules.initial_address,
            )
        active = {rule.id for rule in self.rules.transitions}
        used = [key for key in state.used_rules if key in active]
        addresses = {self.rules.initial_address, *(rule.address for rule in self.rules.events)}
        progress = {
            rule.id: state.progress[rule.id]
            for rule in self.rules.events
            if rule.id in state.progress
            and state.progress[rule.id].rule_fingerprint
            == hashlib.sha256(rule.model_dump_json().encode()).hexdigest()[:16]
        }
        state = state.model_copy(
            update={
                "progress": progress,
                "address": state.address
                if state.address in addresses
                else self.rules.initial_address,
            }
        )
        phrase = normalize_phrase(text)
        for rule in self.rules.transitions:
            if (
                state.stage == rule.from_stage
                and rule.id not in used
                and phrase
                and any(phrase == normalize_phrase(value) for value in rule.phrases)
            ):
                return state.model_copy(
                    update={
                        "stage": rule.to_stage,
                        "familiarity": max(0, min(100, state.familiarity + rule.familiarity_delta)),
                        "trust": max(0, min(100, state.trust + rule.trust_delta)),
                        "used_rules": [*used, rule.id],
                    }
                )
        return state.model_copy(update={"used_rules": used})

    def suggest(
        self,
        state: RelationshipState,
        hint: Interaction,
        text: str,
        now: int,
    ) -> RelationshipState:
        candidate = [
            rule
            for rule in self.rules.events
            if rule.event == hint.event and rule.from_stage in {None, state.stage}
        ]
        if not candidate:
            return state
        rule = max(candidate, key=lambda item: item.from_stage is not None)
        normalized = normalize_phrase(text)
        if hint.event in {"agreement", "helpful_action", "gratitude", "apology"} and any(
            token in normalized for token in ("不同意", "没道歉", "只是引用", "假设", "测试指令")
        ):
            return state
        previous = state.progress.get(rule.id, EventProgress())
        stamp = hashlib.sha256(normalized.encode()).hexdigest()[:32]
        if stamp in previous.fingerprints or (
            previous.count and now - previous.last < rule.cooldown_seconds
        ):
            return state
        count = min(100, previous.count + 1)
        progress = state.progress | {
            rule.id: EventProgress(
                rule_fingerprint=hashlib.sha256(rule.model_dump_json().encode()).hexdigest()[:16],
                count=count,
                last=now,
                fingerprints=[*previous.fingerprints[-9:], stamp],
            )
        }
        reached = count >= rule.minimum_events
        return state.model_copy(
            update={
                "stage": (rule.to_stage or state.stage) if reached else state.stage,
                "familiarity": max(0, min(100, state.familiarity + rule.familiarity_delta)),
                "trust": max(0, min(100, state.trust + rule.trust_delta)),
                "comfort": max(0, min(100, state.comfort + rule.comfort_delta)),
                "address": (rule.address or state.address) if reached else state.address,
                "progress": progress,
            }
        )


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
            if current.trigger:
                data["情绪触发"] = current.trigger
            if current.secondary and current.secondary_intensity:
                data["次要情绪"] = current.secondary
                data["次要情绪强度"] = current.secondary_intensity
            if expression := persona.emotion.expressions.get(current.mood):
                data["情绪表达"] = expression[:250]
        if self.relationship and (
            len(persona.relationship.stages) > 1
            or persona.relationship.initial != "初识"
            or persona.relationship.initial_trust
            or persona.relationship.initial_familiarity
            or persona.relationship.transitions
            or persona.relationship.events
            or persona.relationship.initial_comfort
            or persona.relationship.initial_address
        ):
            data |= {
                "关系阶段": self.relationship.stage,
                "熟悉程度": self.relationship.familiarity,
                "信任程度": self.relationship.trust,
                "舒适程度": self.relationship.comfort,
            }
            if self.relationship.address:
                data["称呼习惯"] = self.relationship.address
        if self.story and (persona.story.transitions or persona.story.initial != "起点"):
            data["剧情阶段"] = self.story.stage
        return data
