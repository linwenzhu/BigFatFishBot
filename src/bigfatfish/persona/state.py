from pydantic import Field

from .config import Config, EmotionRules, Name, normalize_phrase


class EmotionState(Config):
    mood: Name
    intensity: int = Field(0, ge=0, le=100)
    since: int = Field(0, ge=0)


class PersonaState(Config):
    emotion: EmotionState | None = None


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
