import pytest
from openpyxl import Workbook
from test_persona_workbook import fact, sheet

from bigfatfish.persona.compiler import Draft, approve, compile_workbook, review_command


def source(path, *, conflict=False):
    book = Workbook()
    book.active.title = "00_填写指南"
    sheet(
        book,
        "01_身份与定位",
        fact("persona_id", "ID", "compiler-test"),
        fact("name", "姓名", "临时测试"),
        fact("tagline", "定位", "有条理的虚构讲解员"),
    )
    prose = "  " + "角色设定是虚构的。" * 190 + "最后一段保留。  "
    sheet(book, "03_世界观与经历", fact("world_type", "世界", prose))
    sheet(
        book,
        "08_语言与微信表达",
        fact("voice_summary", "语言风格", "平稳、有节奏"),
        fact("ending", "结尾", "必须使用问句"),
    )
    sheet(
        book,
        "09_情绪与状态",
        fact("default_mood", "初始情绪", "平静"),
        fact("happy", "开心", "当用户说“完成任务”时，情绪转为喜悦，强度30，保持2分钟，恢复5分钟。"),
    )
    sheet(
        book,
        "07_关系与社交",
        fact("stages", "阶段", "初识 → 协作"),
        fact("stage_up", "推进", "当用户说“同意合作”时，从初识进入协作。"),
    )
    if conflict:
        sheet(book, "12_边界与真实性", fact("never_do", "禁忌", "禁止使用问句"))
    book.save(path)
    return prose


def test_compiler_preserves_verbatim_sources_and_requires_review(tmp_path):
    path = tmp_path / "source.xlsx"
    prose = source(path)
    draft = compile_workbook(path)
    untouched = next(field for field in draft.persona.source.fields if field.key == "world_type")
    assert untouched.value == prose
    assert untouched.ref == "03_世界观与经历!E5"
    assert draft.persona.profile["world"]["world_type"].text.endswith("最后一段保留。")
    assert draft.persona.source.core_refs and draft.persona.source.voice_refs
    assert "作者对话样例" in draft.missing
    assert not draft.persona.emotion.triggers
    verified = Draft.model_validate_json(draft.model_dump_json())
    final = approve(verified, {rule.id for rule in verified.proposals})
    assert final.emotion.triggers[0].emotion == "喜悦"
    assert final.emotion.hold_seconds == 120 and final.emotion.recovery_seconds == 300
    assert final.relationship.transitions[0].to_stage == "协作"
    output = tmp_path / "runtime.json"
    raw = tmp_path / "draft.json"
    raw.write_text(verified.model_dump_json())
    with pytest.raises(ValueError, match="人审"):
        review_command(raw, output, [], False)
    assert not output.exists()


def test_conflicting_author_instructions_must_be_resolved_before_export(tmp_path):
    path = tmp_path / "source.xlsx"
    source(path, conflict=True)
    draft = compile_workbook(path)
    assert draft.conflicts and "E5" in draft.conflicts[0]
    with pytest.raises(ValueError, match="冲突"):
        approve(draft, set())


async def test_xlsx_semantic_relationship_reaches_runtime(tmp_path):
    from openpyxl import load_workbook

    from bigfatfish.persona.dialogue import Interaction, configured_events
    from bigfatfish.persona.state import RelationshipEngine

    path = tmp_path / "source.xlsx"
    source(path)
    book = load_workbook(path)
    book["07_关系与社交"]["E6"] = "当用户明确同意时，从初识进入协作。"
    book.save(path)
    draft = compile_workbook(path)
    role = approve(draft, {rule.id for rule in draft.proposals})
    assert "agreement" in configured_events(role)
    assert role.source.rule_refs["relationship.events.0"] == "07_关系与社交!E6"
    engine = RelationshipEngine(role.relationship)
    state = engine.advance(None, "")
    a = Interaction(event="agreement", confidence=1, evidence="我明确同意")
    state = engine.suggest(state, a, "我明确同意这次活动", 100)
    state = engine.suggest(state, a, "我明确同意第二次活动", 300)
    assert state.stage == "协作"


def test_lorebook_preserves_natural_rules_and_core_tail_with_coverage(tmp_path):
    from openpyxl import load_workbook

    from bigfatfish.persona.knowledge import KnowledgeIndex
    from bigfatfish.persona.lorebook import coverage

    path = tmp_path / "source.xlsx"
    source(path)
    book = load_workbook(path)
    book["01_身份与定位"]["E7"] = "虚构出身。" * 100 + "赤铜罗盘。"
    sheet(book, "11_记忆与连续性", fact("compression", "记忆提示", "遇到雾桥，记得保留讨论。"))
    book.save(path)
    role = approve(compile_workbook(path), set())
    found = KnowledgeIndex(role)
    assert any("赤铜罗盘" in item.text for item in found.search("赤铜罗盘"))
    assert any("雾桥" in item.text for item in found.search("雾桥"))
    report = {row["id"]: row["paths"] for row in coverage(role)}
    assert {"fixed", "retrieval"} <= set(report["identity.tagline"])
    assert {"retrieval", "review"} <= set(report["memory.compression"])
