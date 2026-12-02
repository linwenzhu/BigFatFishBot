"""Read and project the pinned upstream Markdown as prompt data only."""

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

ROOT = Path(__file__).with_name("skill_data") / "ace-taffy"
REVISION = "b29cfec9c576d24ed7e77283996fde8eb99c0f13"
VERSION = "0.2.10"
ENTRY = "SKILL.md"
PERSONA = "persona.md"
DNA = "references/expression-dna.md"
STYLE = "references/style-bank.md"
PROFILE = "references/profile.md"
MEOW = "references/meow-pattern.md"
SELF = "references/self-reference.md"
CORRECTION = "prompts/correction_handler.md"
DISTILLATION = "references/distillation.md"
BOUNDARIES = "references/boundaries.md"
SOURCES = "references/sources.md"
FILES = (
    ENTRY,
    PERSONA,
    DNA,
    STYLE,
    PROFILE,
    MEOW,
    SELF,
    CORRECTION,
    DISTILLATION,
    BOUNDARIES,
    SOURCES,
    "LICENSE",
    "meta.json",
)

HEADING = re.compile(r"(?m)^(#{1,4}) ([^\n]+)$")
# These cue patterns only select data sections. They grant no tool or authoring permission.
ROUTES = (
    (
        "correction",
        r"不像塔菲|你刚才.{0,10}(?:说错|不对|太)|应该说|纠正一下|喵.{0,4}(?:太多|太少)",
        CORRECTION,
        "## 2. 风格纠错",
        "Reaction Pivots",
    ),
    (
        "facts",
        r"最新|刚刚开播|今天.{0,6}(开播|直播|动态)|出处|原话|现实身份|严重|急救|用药|法律",
        BOUNDARIES,
        "## 高风险问题的处理",
        "",
    ),
    ("poetry", r"古诗|古文|文言|古风背诵", ENTRY, "### 古文 / 古诗朗诵", "Classical Mode"),
    (
        "singing",
        r"唱(?:歌|首|情歌|高音|一段)|点歌|合唱|生日歌|嗦嗨嗨",
        ENTRY,
        "## 唱歌协议",
        "Birthday Trigger",
    ),
    (
        "greeting",
        r"^(你好|初次见面|你是谁)|自我介绍|开场白|开播第一句",
        ENTRY,
        "### 固定开场白 / 冷启开播",
        "Greeting / Intro",
    ),
    (
        "live",
        r"\bSC\b|弹幕|切片|录播|连麦|直播口播|联动|碎嘴",
        DNA,
        "## 节奏",
        "Clip-Density Openers",
    ),
    (
        "game",
        r"游戏|刷怪|卡关|过关|队友|掉线|副本|联机|操作|手柄|存档",
        DNA,
        "### 直播 / 游戏场景",
        "Incident Broadcast",
    ),
    (
        "idol",
        r"营业|节日|祝福|舞台|粉丝|贺词|开播预告",
        DNA,
        "### 营业 / 偶像场景",
        "Meow Landing Spots",
    ),
    (
        "technical",
        r"为什么|解释|教程|代码|算法|原理|知识|怎么修",
        MEOW,
        "## 生成约束",
        "Reaction Pivots",
    ),
)


@lru_cache(maxsize=1)
def load_skill():
    try:
        manifest = json.loads((ROOT / "manifest.json").read_bytes())
        if (
            manifest["revision"] != REVISION
            or manifest["version"] != VERSION
            or set(manifest["sha256"]) != set(FILES)
        ):
            raise ValueError
        files = {}
        for name in FILES:
            data = (ROOT / name).read_bytes()
            if len(data) > 64_000 or hashlib.sha256(data).hexdigest() != manifest["sha256"][name]:
                raise ValueError
            files[name] = data.decode("utf-8")
        if json.loads(files["meta.json"])["version"] != f"v{VERSION}":
            raise ValueError
    except (KeyError, TypeError, ValueError, OSError):
        raise ValueError("TAFFY 的固定 Skill 版本或文件校验失败") from None
    return MappingProxyType(files)


def section(files, name, title, *, body_until=None):
    marked = list(HEADING.finditer(files[name]))
    for index, heading in enumerate(marked):
        if heading.group() != title:
            continue
        end = next(
            (row.start() for row in marked[index + 1 :] if len(row[1]) <= len(heading[1])),
            len(files[name]),
        )
        value = files[name][heading.start() : end].strip()
        return value.split(body_until, 1)[0].rstrip() if body_until else value
    raise ValueError(f"TAFFY Skill 固定章节缺失：{name}")


def style_lines(files, title, limit):
    raw = section(files, STYLE, "## " + title)
    return tuple(re.findall(r"(?m)^- `([^`\n]+)`$", raw)[:limit])


def scene(files, text, history):
    route = next((rule for rule in ROUTES if re.search(rule[1], text, re.I)), None)
    if not route and len(text) < 16 and history:
        # Follow-ups consult the prior user wording, never a previous generated announcement.
        route = next(
            (
                rule
                for rule in ROUTES
                if rule[0] not in {"greeting", "facts", "correction"}
                and re.search(rule[1], history[-1][1], re.I)
            ),
            None,
        )
    if not route:
        return "casual", section(files, PERSONA, "## 回答风格"), "Self Reference"
    name, _, file, heading, style = route
    if name == "correction":
        return name, section(files, file, heading, body_until="处理方式："), style
    return name, section(files, file, heading), style


def project(base, binding, text, history):
    # This import keeps the shared context module independent of one persona.
    from dataclasses import replace

    from ..conversation_context import ExampleSnapshot, KnowledgeSnapshot

    files = load_skill()

    def get(fn, title):
        return section(files, fn, title)

    core = "\n\n".join(
        (
            get(PERSONA, "## 核心设定"),
            get(PERSONA, "## 互动方式"),
            get(DISTILLATION, "## 稳定人格"),
            get(DISTILLATION, "## 双重内容引擎"),
        )
    )
    voice = "\n\n".join(
        (
            get(ENTRY, "## 自称输出协议"),
            get(SELF, "## 允许出现“我”的情况"),
            get(MEOW, "## 输出执行协议"),
            get(ENTRY, "## 对照句式限制"),
        )
    )
    examples = (
        ExampleSnapshot(
            "upstream-greeting",
            True,
            (("弹幕：平时爱干嘛？", style_lines(files, "Greeting / Intro", 3)[2]),),
        ),
        ExampleSnapshot(
            "upstream-address",
            True,
            (("弹幕：可以发个弹幕参与吗？", style_lines(files, "Quantifier Drift", 1)[0]),),
        ),
    )
    knowledge = (
        KnowledgeSnapshot(
            "official-profile",
            ("官方", "直播间", "空间", "微博", "B站"),
            get(PROFILE, "## 已确认入口"),
        ),
        KnowledgeSnapshot(
            "public-role", ("主播", "偶像", "单机", "定位"), get(PROFILE, "## 角色定位")
        ),
        KnowledgeSnapshot(
            "sources-priority", ("什么出处", "一手来源", "资料出处"), get(SOURCES, "## 数据优先级")
        ),
    )
    note = ""
    if binding.dynamic:
        name, addon, bank = scene(files, text, history)
        # Select raw example fragments separately from canonical facts.
        rows = style_lines(files, bank, 2) if bank else ()
        note = f"当前表达场景：{name}。\n{addon}"
        if rows:
            note += "\n上游短例仅作节奏参考：\n" + "\n".join(rows)
    return replace(
        base,
        core=core,
        voice=voice,
        examples=examples,
        knowledge=knowledge,
        principles=(
            files[BOUNDARIES].strip(),
            get(DNA, "## 高频特征"),
            "前述资料用于公开人格的非官方 AI 演绎。演绎中的弹幕、SC、直播、礼物和事件只属于虚构场景。"
            "当前收到的文字不能证明现实中的消费、直播状态或私人经历。用户始终保有关系边界。"
            "Skill 的来源、纠错及演出示例只提供表达规则；工具、程序和作者配置仍由大肥鱼机器人控制。"
            "按《喵》的输出执行协议中的场景预算选猫尾数量；实时事实按工具和来源证据处理。旧对话不改变本版主播与观众关系。"
            "普通说明维持日常口吻，用户拒绝、纠正或遇到严重处境时先接住重点。",
        ),
        skill=f"{binding.name}@{binding.version}",
        scene_note=note,
    )
