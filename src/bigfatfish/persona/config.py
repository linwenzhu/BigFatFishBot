import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

DEFAULT_ID = "default"
RESERVED_IDS = {"info", "help"}
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=32767)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Keywords = Annotated[list[Name], Field(min_length=1, max_length=16)]
Section = Literal[
    "identity",
    "appearance",
    "world",
    "personality",
    "values",
    "lifestyle",
    "social",
    "language",
    "emotion",
    "scenes",
    "memory",
    "boundaries",
    "story",
]


InteractionEvent = Literal[
    "good_news",
    "setback",
    "apology",
    "conflict",
    "boundary",
    "agreement",
    "gratitude",
    "helpful_action",
]

EVENT_CUES = {
    "good_news": ("好消息", "喜讯", "好事", "取得进展"),
    "setback": ("坏消息", "挫折", "遇到困难", "受挫"),
    "apology": ("主动道歉", "道歉", "主动修复"),
    "conflict": ("发生冲突", "产生矛盾", "出现分歧"),
    "boundary": ("设定边界", "要求保持距离", "明确拒绝"),
    "agreement": ("同意合作", "明确同意", "接受协作"),
    "gratitude": ("表示感谢", "主动感谢", "表达谢意"),
    "helpful_action": ("提供帮助", "完成协作", "兑现承诺"),
}


def event_for_cue(cue: str) -> InteractionEvent | None:
    matches = [event for event, words in EVENT_CUES.items() if any(word in cue for word in words)]
    return matches[0] if len(matches) == 1 else None


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Fact(Config):
    label: Name
    text: Text
    priority: Literal["core", "optional"] = "optional"


class Example(Config):
    scene: Text = ""
    user: Text = ""
    reply: Text = ""
    avoid: Text = ""
    note: Text = ""

    @model_validator(mode="after")
    def has_authored_response(self):
        if not (self.reply or self.avoid):
            raise ValueError("样例需要角色回复或反例")
        return self


RoleplayText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=720)
]


class DialogueTurn(Config):
    user: RoleplayText
    reply: RoleplayText


class RoleplayExample(Config):
    id: Identifier
    origin: Literal["synthetic"] | None = None
    cues: list[Name] = Field(default_factory=list, max_length=16)
    turns: list[DialogueTurn] = Field(min_length=1, max_length=4)


class RoleplayLayout(Config):
    relationship: RoleplayText
    scenario: RoleplayText
    reminder: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    fixed_examples: list[RoleplayExample] = Field(default_factory=list, max_length=4)
    dynamic_examples: list[RoleplayExample] = Field(default_factory=list, max_length=24)

    @model_validator(mode="after")
    def validate_examples(self):
        examples = self.fixed_examples + self.dynamic_examples
        if len({example.id for example in examples}) != len(examples):
            raise ValueError("角色对话样例 ID 必须唯一")
        return self


class SceneRule(Config):
    keywords: Keywords
    behavior: Text


class EmotionRule(Config):
    event: InteractionEvent | None = None
    phrases: Keywords
    emotion: Name
    intensity: int = Field(ge=1, le=100)


class EmotionRules(Config):
    initial: Name = "平静"
    types: list[Name] = Field(default_factory=lambda: ["平静"], min_length=1, max_length=32)
    max_step: int = Field(25, ge=1, le=30)
    hold_seconds: int = Field(120, ge=0, le=86400)
    recovery_seconds: int = Field(600, ge=30, le=604800)
    expressions: dict[Name, Text] = Field(default_factory=dict, max_length=32)
    triggers: list[EmotionRule] = Field(default_factory=list, max_length=48)

    @model_validator(mode="after")
    def validate_types(self):
        if len(set(self.types)) != len(self.types) or self.initial not in self.types:
            raise ValueError("情绪类型须唯一且包含初始情绪")
        if not set(self.expressions) <= set(self.types) or any(
            rule.emotion not in self.types for rule in self.triggers
        ):
            raise ValueError("情绪触发规则引用了未声明类型")
        events = [rule.event for rule in self.triggers if rule.event]
        if len(events) != len(set(events)):
            raise ValueError("情绪事件映射重复，请确认同一事件的主情绪")
        return self


class RelationshipRule(Config):
    id: Identifier
    phrases: Keywords
    from_stage: Name
    to_stage: Name
    familiarity_delta: int = Field(0, ge=-10, le=10)
    trust_delta: int = Field(0, ge=-10, le=10)


class RelationshipEventRule(Config):
    id: Identifier
    event: InteractionEvent
    from_stage: Name | None = None
    to_stage: Name | None = None
    minimum_events: int = Field(2, ge=2, le=10)
    cooldown_seconds: int = Field(90, ge=30, le=86400)
    familiarity_delta: int = Field(0, ge=-10, le=10)
    trust_delta: int = Field(0, ge=-10, le=10)
    comfort_delta: int = Field(0, ge=-10, le=10)
    address: Name | None = None

    @model_validator(mode="after")
    def prevents_pressure(self):
        if self.to_stage and not self.from_stage:
            raise ValueError("事件关系转换须明确来源阶段")
        if (
            self.event in {"boundary", "conflict"}
            and max(self.familiarity_delta, self.trust_delta, self.comfort_delta) > 0
        ):
            raise ValueError("边界或分歧事件不得提升关系指标")
        return self


class RelationshipRules(Config):
    initial: Name = "初识"
    stages: list[Name] = Field(default_factory=lambda: ["初识"], min_length=1, max_length=24)
    initial_familiarity: int = Field(0, ge=0, le=100)
    initial_trust: int = Field(0, ge=0, le=100)
    initial_comfort: int = Field(0, ge=0, le=100)
    initial_address: Name | None = None
    habits: list[Text] = Field(default_factory=list, max_length=12)
    boundaries: list[Text] = Field(default_factory=list, max_length=12)
    transitions: list[RelationshipRule] = Field(default_factory=list, max_length=48)
    events: list[RelationshipEventRule] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def validate_transitions(self):
        if len(set(self.stages)) != len(self.stages) or self.initial not in self.stages:
            raise ValueError("关系阶段须唯一且包含初始阶段")
        rules = {rule.id for rule in [*self.transitions, *self.events]}
        if len(rules) != len(self.transitions) + len(self.events):
            raise ValueError("关系规则 ID 重复")
        for rule in self.transitions:
            if not {rule.from_stage, rule.to_stage} <= set(self.stages):
                raise ValueError("关系规则引用了未声明阶段")
            if abs(self.stages.index(rule.from_stage) - self.stages.index(rule.to_stage)) > 1:
                raise ValueError("关系规则每次最多变化一个阶段")
        seen = set()
        for rule in self.events:
            condition = (rule.event, rule.from_stage)
            if condition in seen:
                raise ValueError("关系事件及来源阶段的组合重复")
            seen.add(condition)
            if not {rule.from_stage, rule.to_stage} - {None} <= set(self.stages):
                raise ValueError("关系事件引用了未声明阶段")
            if rule.from_stage and rule.to_stage:
                difference = self.stages.index(rule.to_stage) - self.stages.index(rule.from_stage)
                if abs(difference) > 1 or (
                    difference > 0 and rule.event in {"boundary", "conflict"}
                ):
                    raise ValueError("关系事件只能推进一个阶段，边界或分歧不可推进")
        return self


class StoryRule(Config):
    phrases: Keywords
    from_stage: Name
    to_stage: Name


class StoryRules(Config):
    initial: Name = "起点"
    stages: list[Name] = Field(default_factory=lambda: ["起点"], min_length=1, max_length=36)
    transitions: list[StoryRule] = Field(default_factory=list, max_length=48)

    @model_validator(mode="after")
    def validate_transitions(self):
        if len(set(self.stages)) != len(self.stages) or self.initial not in self.stages:
            raise ValueError("剧情阶段须唯一且包含起点")
        if any(
            not {rule.from_stage, rule.to_stage} <= set(self.stages) for rule in self.transitions
        ):
            raise ValueError("剧情规则引用了未声明阶段")
        return self


class DeliveryStyle(Config):
    layout: Literal["single", "natural", "sentence"] = "single"
    max_bubbles: int = Field(3, ge=1, le=5)
    delay_min: float = Field(0.4, ge=0, le=5)
    delay_max: float = Field(1.2, ge=0, le=5)
    length: Literal["adaptive", "brief", "detailed"] = "adaptive"

    @model_validator(mode="after")
    def ordered_delay(self):
        if self.delay_min > self.delay_max:
            raise ValueError("最短发送间隔不能大于最长发送间隔")
        return self


class ReplyStyle(DeliveryStyle):
    cadence: Literal["balanced", "short", "flowing"] = "balanced"
    catchphrases: list[Name] = Field(default_factory=list, max_length=10)
    catchphrase_interval: int = Field(6, ge=1, le=30)
    emojis: Literal["free", "sparse", "none"] = "free"
    punctuation: Annotated[str, StringConstraints(max_length=200)] = ""
    followup: Literal["automatic", "useful", "avoid"] = "automatic"
    light_markdown: bool = True
    avoid_repetition: bool = True
    explicit_stage_directions: bool = False


class ModelParameters(Config):
    temperature: float | None = Field(None, ge=0, le=2)
    top_p: float | None = Field(None, gt=0, le=1)
    max_tokens: int | None = Field(None, ge=32, le=8000)


class SourceField(Config):
    section: Section | Literal["engineering"]
    key: str
    label: Name
    sheet: str
    cell: str
    value: Annotated[str, StringConstraints(max_length=32767)]
    priority: Literal["core", "optional"] = "optional"

    @property
    def ref(self) -> str:
        return f"{self.sheet}!{self.cell}"

    @property
    def field_id(self) -> str:
        return f"{self.section}.{self.key}"


class SourceExample(Config):
    sheet: str
    cells: dict[str, str]
    values: dict[str, str]


class PersonaSource(Config):
    fields: list[SourceField] = Field(max_length=1500)
    examples: list[SourceExample] = Field(default_factory=list, max_length=60)
    core_refs: list[str] = Field(default_factory=list, max_length=36)
    voice_refs: list[str] = Field(default_factory=list, max_length=36)
    lorebook_refs: list[str] = Field(default_factory=list, max_length=1500)
    rule_refs: dict[str, str] = Field(default_factory=dict, max_length=160)

    @model_validator(mode="after")
    def validate_refs(self):
        refs = {field.field_id for field in self.fields}
        if (
            len(refs) != len(self.fields)
            or not set(self.core_refs + self.voice_refs + self.lorebook_refs) <= refs
            or not set(self.rule_refs.values()) <= {item.ref for item in self.fields}
        ):
            raise ValueError("原始字段重复或核心字段溯源缺失")
        return self


class CharacterKnowledge(Config):
    visibility: Literal["public", "character"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1400)]


class ToolPolicy(Config):
    allow: tuple[Identifier, ...] | None = None
    deny: tuple[Identifier, ...] = ()
    auto_web: bool = True
    reality: bool = True
    fiction: bool = True
    show_sources: bool = True
    style: Annotated[str, StringConstraints(strip_whitespace=True, max_length=240)] = ""
    fiction_topics: list[Name] = Field(default_factory=list, max_length=40)


class SkillBinding(Config):
    name: Literal["ace-taffy"]
    version: Literal["0.2.10"]
    dynamic: bool = True


class Persona(Config):
    schema_version: Literal[1] = 1
    id: Identifier
    version: int = Field(1, ge=1, le=2147483647)
    name: Name
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=280)] = ""
    enabled: bool = True
    finite_view: bool = False
    visibility: Literal["public", "private"] = "public"
    story_tracks: dict[Identifier, Name] = Field(default_factory=dict, max_length=10)
    knowledge: dict[Identifier, CharacterKnowledge] = Field(default_factory=dict, max_length=100)
    test_only: bool = False
    context_profile: Literal["layered", "card"] = "layered"
    state_mode: Literal["context", "narrative", "rules"] | None = None
    core: Annotated[str, StringConstraints(strip_whitespace=True, max_length=3600)] = ""
    voice: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1800)] = ""
    roleplay: RoleplayLayout | None = None
    skill: SkillBinding | None = None
    profile: dict[Section, Annotated[dict[str, Fact], Field(max_length=64)]] = Field(
        default_factory=dict
    )
    source: PersonaSource | None = None
    retrieval_aliases: dict[Name, Keywords] = Field(default_factory=dict, max_length=40)
    engineering_notes: dict[str, Text] = Field(default_factory=dict, max_length=48)
    scenes: list[SceneRule] = Field(default_factory=list, max_length=60)
    examples: list[Example] = Field(default_factory=list, max_length=60)
    emotion: EmotionRules = Field(default_factory=EmotionRules)
    relationship: RelationshipRules = Field(default_factory=RelationshipRules)
    story: StoryRules = Field(default_factory=StoryRules)
    reply_style: ReplyStyle = Field(default_factory=ReplyStyle)
    model: ModelParameters = Field(default_factory=ModelParameters)
    tool_policy: ToolPolicy = Field(default_factory=ToolPolicy)

    @property
    def selected_state_mode(self) -> str:
        if self.state_mode:
            return self.state_mode
        # Older role files opt in through their explicitly configured state rules.
        if (
            self.emotion.model_fields_set
            or self.relationship.model_fields_set
            or self.story.model_fields_set
        ):
            return "rules"
        return "context"

    @model_validator(mode="after")
    def validate_id(self):
        if self.skill and (self.id != "ace_taffy" or self.version < 2 or not self.roleplay):
            raise ValueError("原版 Skill 只可绑定至 TAFFY v2 或后续版本")
        if self.id in RESERVED_IDS:
            raise ValueError("角色 ID 与命令保留字冲突")
        if self.id == DEFAULT_ID and (not self.enabled or self.test_only):
            raise ValueError("默认助手必须启用")
        if self.roleplay and (self.id == DEFAULT_ID or not self.core or not self.voice):
            raise ValueError("角色扮演布局仅用于具有核心设定与独立口吻的角色")
        return self


def validation_messages(error) -> list[str]:
    return [
        f"{'.'.join(map(str, item['loc'])) or '配置'} {item['msg']}"
        for item in error.errors(include_input=False, include_url=False)
    ]


def normalize_phrase(text: str) -> str:
    return re.sub(r"[\s。！!？?，,；;：:、]+", "", text).casefold()
