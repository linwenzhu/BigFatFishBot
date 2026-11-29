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
    assert prompt[1]["role"] == "user" and "平静" in prompt[1]["content"]
    assert prompt[-3]["content"] == "近期对话"
    assert prompt[-1] == {"role": "user", "content": text}
    assert sum(len(message["content"]) + ROLE_OVERHEAD for message in prompt) <= 1800
