import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, time
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError

from ..files import atomic_write
from .config import DEFAULT_ID, Persona, SourceExample, SourceField, validation_messages
from .registry import MAX_CONFIG_BYTES, RegistryError, load_persona

SECTION_NAMES = {
    "01_身份与定位": "identity",
    "02_外貌与感官": "appearance",
    "03_世界观与经历": "world",
    "04_性格与心理": "personality",
    "05_价值观与原则": "values",
    "06_生活兴趣与能力": "lifestyle",
    "07_关系与社交": "social",
    "08_语言与微信表达": "language",
    "09_情绪与状态": "emotion",
    "10_场景行为规则": "scenes",
    "11_记忆与连续性": "memory",
    "12_边界与真实性": "boundaries",
    "13_人格切换与工程": "engineering",
    "14_角色细化与剧情": "story",
}
AUTHOR_HEADER = "你的角色设定（填写）"
EXAMPLES_NAME = "15_对话样例"
MAX_WORKBOOK_BYTES = 6 * 1024 * 1024
MAX_UNPACKED_BYTES = 24 * 1024 * 1024


@dataclass
class ImportReport:
    fields: int = 0
    examples: int = 0
    sheets: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    persona: Persona | None = None
    source_fields: list[SourceField] = field(default_factory=list)
    source_examples: list[SourceExample] = field(default_factory=list)
    profile: dict[str, dict] = field(default_factory=dict)
    dialogue: list[dict] = field(default_factory=list)

    def public(self) -> str:
        return (
            json.dumps(
                {
                    "valid": self.persona is not None and not self.errors,
                    "mapped_sheets": self.sheets,
                    "authored_fields": self.fields,
                    "authored_examples": self.examples,
                    "errors": self.errors,
                    "warnings": self.warnings,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )


def _value(cell) -> str:
    if cell.data_type in {"f", "e"}:
        raise ValueError("填写区须为文字或常量，公式和错误单元格无法导入")
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return str(value).lower()
    return str(value).strip()


def _columns(header, required: tuple[str, ...]) -> dict[str, int]:
    labels = [_value(cell) for cell in header]
    if any(labels.count(label) != 1 for label in required):
        raise ValueError("表头缺失或重复，请保留原模板作者填写栏")
    return {label: labels.index(label) for label in required}


def _range(sheet):
    sheet.reset_dimensions()
    return iter(sheet.iter_rows(min_row=4, max_col=14))


def _fields(sheet, report: ImportReport) -> dict[str, dict]:
    rows = _range(sheet)
    columns = _columns(next(rows, ()), ("字段 ID", "设定项目", AUTHOR_HEADER, "优先级"))
    facts = {}
    seen = set()
    for number, row in enumerate(rows, start=5):
        if number > 900:
            raise ValueError("超过模板支持的最大行号 900")
        key = _value(row[columns["字段 ID"]])
        try:
            value = _value(row[columns[AUTHOR_HEADER]])
            if not key:
                if value:
                    raise ValueError("填写了内容但缺少字段 ID")
                continue
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) or key in seen:
                raise ValueError("字段 ID 重复或格式无效")
            seen.add(key)
            if value:
                priority = _value(row[columns["优先级"]])
                field_cell = row[columns[AUTHOR_HEADER]]
                label = _value(row[columns["设定项目"]]) or key
                level = "core" if priority in {"核心", "必填", "高"} else "optional"
                report.source_fields.append(
                    SourceField(
                        section=SECTION_NAMES[sheet.title],
                        key=key,
                        label=label,
                        sheet=sheet.title,
                        cell=field_cell.coordinate,
                        value=field_cell.value if isinstance(field_cell.value, str) else value,
                        priority=level,
                    )
                )
                facts[key] = {
                    "label": label,
                    "text": value,
                    "priority": level,
                }
        except ValueError as error:
            report.errors.append(f"{sheet.title} 第 {number} 行 · {error}")
    return facts


def _examples(sheet, report: ImportReport) -> list[dict]:
    names = (
        "样例 ID",
        "场景",
        "用户输入（参考）",
        "角色回复（填写）",
        "不希望的回复（填写）",
        "补充说明（填写）",
    )
    rows = _range(sheet)
    positions = _columns(next(rows, ()), names)
    examples = []
    seen = set()
    for number, row in enumerate(rows, start=5):
        if number > 900:
            raise ValueError("超过模板支持的最大行号 900")
        try:
            key, scene, user, reply, avoid, note = (_value(row[positions[name]]) for name in names)
            if reply or avoid or note:
                output = {
                    "scene": scene,
                    "user": user,
                    "reply": reply,
                    "avoid": avoid,
                    "note": note,
                }
                author_columns = {
                    "reply": "角色回复（填写）",
                    "avoid": "不希望的回复（填写）",
                    "note": "补充说明（填写）",
                }
                cells = {
                    key: row[positions[label]]
                    for key, label in author_columns.items()
                    if output[key]
                }
                report.source_examples.append(
                    SourceExample(
                        sheet=sheet.title,
                        cells={key: cell.coordinate for key, cell in cells.items()},
                        values={key: str(cell.value) for key, cell in cells.items()},
                    )
                )
                if not (reply or avoid):
                    report.warnings.append(f"{sheet.title} 第 {number} 行只有备注，未作为对话样例")
                    continue
                if not key or key in seen:
                    raise ValueError("已填写样例的 ID 缺失或重复")
                seen.add(key)
                examples.append(output)
        except ValueError as error:
            report.errors.append(f"{sheet.title} 第 {number} 行 · {error}")
    return examples


def _text(profile: dict, section: str, key: str) -> str:
    return profile.get(section, {}).get(key, {}).get("text", "")


def _version(text: str | None, label: str, report: ImportReport) -> int | None:
    if not text:
        return None
    match = re.fullmatch(r"[vV]?([1-9][0-9]{0,9})", text)
    if match:
        return int(match[1])
    report.errors.append(f"{label} 必须是正整数配置版本")
    return None


def _structured(text: str, expected: type, path: str, report: ImportReport):
    if not text or text[0] not in "[{":
        return None
    try:
        value = json.loads(text)
        if not isinstance(value, expected):
            raise ValueError()
        return value
    except ValueError:
        report.errors.append(f"{path} 的结构化 JSON 无效")
        return None


def _runtime(profile: dict, report: ImportReport) -> dict:
    result = {}
    mapping = {
        "emotion": ("emotion", {"emotion_set": ("types", list), "transition": ("triggers", list)}),
        "relationship": ("social", {"stages": ("stages", list), "stage_up": ("transitions", list)}),
        "story": ("story", {"arc": ("stages", list), "branches": ("transitions", list)}),
    }
    for output, (section, fields) in mapping.items():
        options = {}
        for key, (target, kind) in fields.items():
            value = _structured(_text(profile, section, key), kind, f"{section}.{key}", report)
            if value is not None:
                options[target] = value
        if output == "relationship":
            downgrade = _structured(
                _text(profile, "social", "stage_down"), list, "social.stage_down", report
            )
            if downgrade is not None:
                options["transitions"] = [*options.get("transitions", []), *downgrade]
        if "stages" in options and options["stages"]:
            options["initial"] = options["stages"][0]
        if output == "emotion":
            initial = _text(profile, "emotion", "default_mood")
            if initial:
                options["initial"] = initial
                if "types" not in options:
                    options["types"] = [initial]
            elif options.get("types"):
                options["initial"] = options["types"][0]
        if output == "relationship":
            distance = _text(profile, "social", "initial_distance")
            if re.fullmatch(r"-?[0-9]{1,3}", distance):
                options["initial_familiarity"] = int(distance)
        if options:
            result[output] = options
    scenes = []
    for key, fact in profile.get("scenes", {}).items():
        value = _structured(fact["text"], dict, f"scenes.{key}", report)
        if value is not None:
            scenes.append(value)
    if scenes:
        result["scenes"] = scenes
    return result


def _candidate(
    profile: dict, examples: list[dict], report: ImportReport, *, legacy_rules: bool = True
) -> Persona | None:
    def get(section: str, key: str) -> str:
        return _text(profile, section, key)

    primary_id = get("identity", "persona_id")
    engineering_id = get("engineering", "id")
    if primary_id and engineering_id and primary_id != engineering_id:
        report.errors.append("01 与 13 的人格 ID 不一致")
    identity_version = _version(get("identity", "version"), "01 设定版本", report)
    engineering_version = _version(get("engineering", "version"), "13 配置版本", report)
    if identity_version and engineering_version and identity_version != engineering_version:
        report.errors.append("01 与 13 的配置版本不一致")
    id_ = primary_id or engineering_id
    name = get("engineering", "display_name") or get("identity", "name")
    if not id_ or not name:
        report.errors.append("缺少必填项：人格 ID 与显示名称")
    if id_ == DEFAULT_ID:
        report.errors.append("default 为系统保留人格 ID")
    enabled = get("engineering", "enabled").lower()
    if enabled and enabled not in {"true", "false", "是", "否", "0", "1"}:
        report.errors.append("13 是否启用须为 true/false、是/否或 1/0")
    if get("engineering", "default").lower() in {"true", "是", "1"}:
        report.errors.append("导入角色不能覆盖系统默认助手")
    engine_model = get("engineering", "model_config")
    options = (
        _structured(engine_model, dict, "engineering.model_config", report)
        if legacy_rules
        else None
    )
    if engine_model and options is None:
        report.warnings.append("模型参数仅支持结构化 JSON，普通文字作为工程说明保留")
    metadata = {
        key: item["text"]
        for key, item in profile.get("engineering", {}).items()
        if key not in {"id", "display_name", "description", "enabled", "version", "default"}
        and (key != "model_config" or options is None)
    }
    profile_data = {key: value for key, value in profile.items() if key != "engineering" and value}
    data = _runtime(profile_data, report) if legacy_rules else {}
    if report.errors:
        return None
    core = " · ".join(
        item
        for item in (
            get("identity", "tagline"),
            get("identity", "invariants"),
            get("personality", "traits"),
        )
        if item
    )
    try:
        return Persona.model_validate(
            {
                "id": id_,
                "name": name,
                "version": identity_version or engineering_version or 1,
                "description": get("engineering", "description")
                or get("identity", "tagline")[:280],
                "enabled": enabled not in {"false", "否", "0"},
                "core": core[:400] if legacy_rules else "",
                "voice": get("language", "voice_summary")[:200] if legacy_rules else "",
                "profile": profile_data,
                "engineering_notes": metadata,
                "examples": examples,
                "model": options or {},
                **data,
            }
        )
    except ValidationError as error:
        report.errors.extend(validation_messages(error))
        return None


def require_public_workbook(workbook) -> None:
    for sheet in workbook:
        title = unicodedata.normalize("NFKC", sheet.title).casefold()
        if any(
            marker in title for marker in ("作者专用", "作者私有", "隐藏剧情", "author", "secret")
        ):
            raise ValueError("工作簿包含作者专用资料。请先审核普通页和样例，另行制作公开版。")
        if sheet.sheet_state != "visible":
            raise ValueError("工作簿含非公开工作表，公开导入已停止。")
        for row in sheet.iter_rows(min_row=1, max_row=8, max_col=12, values_only=True):
            header = " ".join(str(cell) for cell in row if cell is not None)
            if "开局知情范围" in header and "揭晓依据" in header:
                raise ValueError("工作簿包含角色视角权限表，公开导入已停止。")


def import_workbook(
    path: Path, *, previous: Path | None = None, legacy_rules: bool = True
) -> ImportReport:
    report = ImportReport()
    profile = {}
    examples = []
    try:
        if path.suffix.lower() != ".xlsx" or path.stat().st_size > MAX_WORKBOOK_BYTES:
            raise ValueError("只接受不超过 6 MiB 的 .xlsx 文件")
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 150 or sum(item.file_size for item in entries) > MAX_UNPACKED_BYTES:
                raise ValueError("Excel 工作簿的解包内容超过导入限制")
        with path.open("rb") as source:
            workbook = load_workbook(source, read_only=True, keep_links=False)
            try:
                require_public_workbook(workbook)
                for sheet in workbook:
                    section = SECTION_NAMES.get(sheet.title)
                    if section:
                        profile[section] = _fields(sheet, report)
                        report.sheets += 1
                    if sheet.title == EXAMPLES_NAME:
                        examples = _examples(sheet, report)
                        report.sheets += 1
            finally:
                workbook.close()
    except (OSError, BadZipFile, InvalidFileException, KeyError, SyntaxError) as error:
        report.errors.append(f"无法读取工作簿（{type(error).__name__}）")
    except ValueError as error:
        report.errors.append(str(error))
    report.profile, report.dialogue = profile, examples
    report.fields = sum(len(section) for section in profile.values())
    report.examples = len(examples)
    if not report.sheets:
        report.errors.append("没有找到受支持的角色设定工作表")
    if not report.errors:
        report.persona = _candidate(profile, examples, report, legacy_rules=legacy_rules)
    if report.persona and previous:
        try:
            with previous.open("rb") as stream:
                current = load_persona(stream.read(MAX_CONFIG_BYTES + 1), "上一版配置")
            if report.persona.id != current.id or report.persona.version <= current.version:
                report.errors.append("更新须使用相同人格 ID 和更高版本号")
        except (OSError, RegistryError) as error:
            report.errors.append(f"无法验证上一版配置（{type(error).__name__}）")
    return report


def export_new(path: Path, text: str) -> None:
    # The exclusive reservation prevents accidental overwrite, including a race with another import.
    with path.open("x", encoding="utf-8"):
        pass
    try:
        atomic_write(path, text)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def import_command(
    path: Path, output: Path | None, report_path: Path | None, previous: Path | None
) -> int:
    if output and report_path and output.resolve() == report_path.resolve():
        raise ValueError("配置输出与校验报告须使用不同路径")
    report = import_workbook(path, previous=previous)
    if report.persona and not report.errors and output:
        data = report.persona.model_dump(exclude_defaults=True, exclude_none=True)
        data |= {"schema_version": 1, "version": report.persona.version}
        content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        if len(content.encode()) > MAX_CONFIG_BYTES:
            report.errors.append("转换后的角色配置超过 2 MiB")
        else:
            export_new(output, content)
    public = report.public()
    if report_path:
        export_new(report_path, public)
    print(public, end="")
    return 1 if report.errors else 0
