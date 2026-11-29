import json

from openpyxl import Workbook

from bigfatfish.persona.workbook import AUTHOR_HEADER, import_command, import_workbook

HEADERS = (
    "字段 ID",
    "类别",
    "设定项目",
    "填写提示",
    AUTHOR_HEADER,
    "参考示例（仅供灵感）",
    "优先级",
)
EXAMPLE_HEADERS = (
    "样例 ID",
    "场景",
    "用户输入（参考）",
    "角色回复（填写）",
    "不希望的回复（填写）",
    "检查要点",
    "补充说明（填写）",
)


def sheet(workbook, name, *rows, headers=HEADERS):
    ws = workbook.create_sheet(name)
    ws["A4"] = headers[0]
    for column, title in enumerate(headers, start=1):
        ws.cell(4, column, title)
    for row in rows:
        ws.append(row)
    return ws


def fact(key, label, entered=None):
    return (key, "测试类别", label, "参考提示不能导入", entered, "参考设定不能导入", "核心")


def workbook(path, *, enabled=False, id_conflict=False, formula=False, populated=True):
    doc = Workbook()
    doc.active.title = "00_填写指南"
    doc.active["E5"] = "指南不应导入"
    identity = sheet(
        doc,
        "01_身份与定位",
        fact("persona_id", "人格 ID", "fixture" if populated else None),
        fact("name", "姓名", "临时夹具" if populated else None),
        fact("version", "版本", 2 if populated else None),
    )
    identity.cell(8, 5, "=1+1" if formula else None)
    if formula:
        identity.cell(8, 1, "age")
        identity.cell(8, 3, "年龄")
    sheet(
        doc,
        "13_人格切换与工程",
        fact("id", "编号", "another" if id_conflict else None),
        fact("enabled", "启用", enabled if populated else None),
        fact("model_config", "模型参数", '{"max_tokens": 130}' if populated else None),
        fact("description", "简介", "作者填写的简介" if populated else None),
    )
    if populated:
        sheet(
            doc,
            "08_语言与微信表达",
            fact("voice_summary", "语言摘要", "一句真实样例语言"),
            fact("greeting", "问候", None),
        )
        sheet(
            doc,
            "09_情绪与状态",
            fact("default_mood", "情绪", "冷静"),
            fact("emotion_set", "情绪集", '["冷静","关注"]'),
            fact(
                "transition",
                "变化规则",
                '[{"phrases":["开始关注"],"emotion":"关注","intensity":17}]',
            ),
        )
    sheet(
        doc,
        "15_对话样例",
        ("D01", "主题", "没填回复的示例输入", None, None, "仅参考检查点", None),
        (
            "D02",
            "主题",
            "对话输入参考",
            "作者填写的角色回复" if populated else None,
            None,
            "仅参考检查点",
            None,
        ),
        headers=EXAMPLE_HEADERS,
    )
    doc.save(path)


def test_actual_template_columns_only_import_authored_fields_and_examples(tmp_path):
    xlsx = tmp_path / "fixture.xlsx"
    workbook(xlsx)
    output = tmp_path / "result.json"
    report = tmp_path / "report.json"
    assert import_command(xlsx, output, report, None) == 0
    result = json.loads(output.read_text())
    assert result["version"] == 2 and result["enabled"] is False
    assert result["voice"] == "一句真实样例语言"
    assert result["description"] == "作者填写的简介"
    assert result["model"]["max_tokens"] == 130
    assert result["emotion"]["initial"] == "冷静"
    assert result["emotion"]["triggers"][0]["intensity"] == 17
    assert len(result["examples"]) == 1
    assert result["examples"][0]["reply"] == "作者填写的角色回复"
    for ignored in (
        "参考设定不能导入",
        "参考提示不能导入",
        "仅参考检查点",
        "没填回复的示例输入",
        "指南不应导入",
    ):
        assert ignored not in output.read_text()
    assert json.loads(report.read_text())["valid"]
    stale = import_workbook(xlsx, previous=output)
    assert any("更高版本号" in issue for issue in stale.errors)


def test_blank_template_has_report_but_never_creates_persona(tmp_path):
    xlsx = tmp_path / "empty.xlsx"
    workbook(xlsx, populated=False)
    output = tmp_path / "role.json"
    report = tmp_path / "report.json"
    assert import_command(xlsx, output, report, None) == 1
    assert not output.exists()
    result = json.loads(report.read_text())
    assert result["authored_fields"] == result["authored_examples"] == 0
    assert any("必填" in issue for issue in result["errors"])


def test_workbook_reports_formula_and_id_conflict_without_synthesizing_values(tmp_path):
    xlsx = tmp_path / "bad.xlsx"
    workbook(xlsx, formula=True)
    assert any("公式" in item for item in import_workbook(xlsx).errors)
    workbook(xlsx, id_conflict=True)
    report = import_workbook(xlsx)
    assert report.persona is None and any("ID 不一致" in issue for issue in report.errors)
