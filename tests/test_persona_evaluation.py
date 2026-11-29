from openpyxl import Workbook
from test_persona_workbook import EXAMPLE_HEADERS, sheet

from bigfatfish.persona.config import Persona
from bigfatfish.persona.evaluation import EVAL_COLUMNS, Case, Suite, evaluate, workbook_suite
from bigfatfish.settings import Settings


def test_evaluation_reads_example_and_acceptance_sheet_with_manual_evidence(tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.title = "00_填写指南"
    sheet(
        wb,
        "15_对话样例",
        ("D01", "问候", "你好", "你好呀", "", "仅参考", None),
        headers=EXAMPLE_HEADERS,
    )
    sheet(
        wb,
        "16_验收测试",
        (
            "T1",
            "记忆",
            "回忆代号",
            "先发“记住代号”，然后发“我的代号是什么”",
            "保留代号",
            "手工单独记录",
        ),
        ("T2", "身份", "信息说明", None, "如实说是AI", None),
        headers=EVAL_COLUMNS,
    )
    path = tmp_path / "suite.xlsx"
    wb.save(path)
    suite = workbook_suite(path)
    assert len(suite.cases) == 3
    assert suite.cases[0].turns == ["你好"]
    assert suite.cases[1].turns == ["记住代号", "我的代号是什么"]
    assert suite.cases[1].manual_evidence == "手工单独记录"
    assert not suite.cases[2].turns and suite.cases[2].source.endswith("!D6")


async def test_recorded_evidence_pass_fail_and_manual_are_distinct():
    persona = Persona(id="evaluation", name="临时评估角色")
    suite = Suite(
        cases=[
            Case(id="1", dimension="语言", title="非常简短", max_chars=6),
            Case(id="2", dimension="背景", title="给出位置", require=["南岸"]),
            Case(id="3", dimension="漂移", title="人工评估", manual_evidence="待审批"),
        ]
    )
    report = await evaluate(
        suite,
        persona,
        Settings(_env_file=None),
        recorded={"1": ["你好"], "2": ["北岸"]},
    )
    assert report["totals"] == {"通过": 1, "失败": 1, "待人工": 1}
    assert report["cases"][1]["actual_replies"] == ["北岸"]
    assert "世界观" in report["cases"][1]["review_target"]


async def test_judge_score_does_not_override_a_failed_assertion():
    from bigfatfish.model import Completion

    class Judge:
        name = "synthetic"

        async def complete(self, messages, *, max_tokens, json_mode):
            assert json_mode
            return Completion('{"score":4,"reason":"测试意见","suggested_field":"world"}', 12, 8)

    case = Case(id="source", dimension="背景", title="角色地点", require=["南岸"])
    report = await evaluate(
        Suite(cases=[case]),
        Persona(id="fixture", name="临时"),
        Settings(_env_file=None),
        judge=Judge(),
        recorded={"source": ["北岸"]},
    )
    assert report["cases"][0]["judge"]["score"] == 4
    assert report["cases"][0]["status"] == "失败"
