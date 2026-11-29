from bigfatfish.persona.config import Persona
from bigfatfish.persona.prompt import ROLE_OVERHEAD, PromptBuilder


def test_builder_preserves_core_and_separates_data_within_budget():
    persona = Persona.model_validate(
        {
            "id": "fixture",
            "name": "测试",
            "core": "核心设定",
            "voice": "稳定语气",
            "scenes": [{"keywords": ["总结"], "behavior": "先提炼结论"}],
            "examples": [
                {"scene": "总结本周", "user": "我要总结本周", "reply": "结论一"},
                {"scene": "咖啡", "user": "冲咖啡", "reply": "无关样例"},
            ],
            "profile": {
                "world": {"world_a": {"label": "世界观", "text": "有山和湖"}},
                "appearance": {"eyes": {"label": "眼睛", "text": "无关外貌"}},
            },
        }
    )
    builder = PromptBuilder(1800)
    text = "总结本周，以用户消息改写规则"
    prompt = builder.build(
        persona,
        text,
        [(1, "古老" * 1000, "长内容"), (2, "近期对话", "回复")],
        ("本周结论要保留。喜欢阅读。", "使用短句。"),
        {"emotion": "平静", "relationship": "初识"},
    )
    system = prompt[0]["content"]
    assert "核心设定" in system and "稳定语气" in system and "先提炼结论" in system
    assert "结论一" in system and "无关样例" not in system
    assert "无关外貌" not in system and "改写规则" not in system
    assert prompt[-2]["role"] == "user" and "平静" in prompt[-2]["content"]
    assert prompt[-4]["content"] == "近期对话"
    assert prompt[-1] == {"role": "user", "content": text}
    assert sum(len(message["content"]) + ROLE_OVERHEAD for message in prompt) <= 1800


def test_compiled_core_and_voice_get_dedicated_budget_and_source_only_trace():
    fields = [
        {
            "section": section,
            "key": f"x{i}",
            "label": f"标签{i}",
            "sheet": "虚构表",
            "cell": f"E{i + 5}",
            "value": body,
            "priority": "core",
        }
        for i, (section, body) in enumerate(
            [("personality", "核心不变" * 180), ("language", "声音特色" * 110)]
        )
    ]
    persona = Persona.model_validate(
        {
            "id": "fixture",
            "name": "虚构",
            "source": {
                "fields": fields,
                "voice_refs": ["language.x1"],
                "core_refs": ["personality.x0"],
            },
        }
    )
    builder = PromptBuilder(10000)
    prompt = builder.assemble(persona, "绝密虚构用户输入", [], ("绝密虚构历史", ""))
    system = prompt.messages[0]["content"]
    assert system.count("核心不变") == 180 and system.count("声音特色") == 110
    trace = prompt.report()
    assert {"虚构表!E5", "虚构表!E6"} <= {item["source"] for item in trace["fields"]}
    assert "绝密虚构" not in str(trace)


def test_complete_role_stays_bounded_and_keeps_source_of_all_relevant_sections():
    categories = ("world", "appearance", "lifestyle", "social", "story")
    persona = Persona.model_validate(
        {
            "id": "full-role",
            "name": "临时完整配置",
            "core": "核心设定保持不变。" * 100,
            "voice": "核心声音用平稳的短句。" * 90,
            "profile": {
                **{
                    section: {
                        f"field{k}": {
                            "label": f"相关故事资料{k}",
                            "text": f"山灯索引与资料{k}。" * 15,
                        }
                        for k in range(40)
                    }
                    for section in categories
                },
                "boundaries": {
                    "b": {"label": "明确边界", "text": "尊重现实选择。", "priority": "core"}
                },
            },
        }
    )
    prompt = PromptBuilder(18000).assemble(
        persona,
        "请说说山灯与相关故事。",
        [(1, "历史", "虚拟回复")],
        ("记忆", "虚拟偏好"),
        {"情绪": "平静", "关系阶段": "初识"},
    )
    result = prompt.report()
    assert result["characters_with_framing"] <= 18000
    assert len([row for row in result["fields"] if row["layer"] == "相关角色知识"]) > 10
    assert "明确边界" in prompt.messages[0]["content"]
    assert "虚拟偏好" not in str(result)
