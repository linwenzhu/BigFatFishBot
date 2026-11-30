from bigfatfish.persona.config import ReplyStyle
from bigfatfish.persona.style import bubbles, shape_reply, style_instruction


def test_wechat_style_optional_and_keeps_requested_formatting():
    style = ReplyStyle.model_validate(
        {
            "cadence": "short",
            "layout": "natural",
            "max_bubbles": 2,
            "emojis": "none",
            "catchphrases": ["慢慢来"],
            "followup": "avoid",
        }
    )
    history = [(1, "测试", "慢慢来。")]
    prompt = style_instruction(style, "随便聊", history)
    assert "短句" in prompt and "暂缓再用：慢慢来" in prompt
    assert "日常话题先直接回应" not in style_instruction(style, "详细解释原理", history)
    text = shape_reply("先说第一段 😀\n\n再说第二段。\n慢慢来。", style, "随便聊", history)
    assert "😀" not in text and "慢慢来" not in text
    assert bubbles(text, style, 200, 5) == ["先说第一段", "再说第二段。"]
    assert shape_reply("慢慢来 😀", style, "原样返回", history) == "慢慢来 😀"
    assert bubbles(text, None, 200, 5) == [text]


def test_chat_stage_directions_can_be_restricted_to_explicit_roleplay():
    style = ReplyStyle(explicit_stage_directions=True)
    reply = "（放下手里乐谱）我听着。\n（沉默几秒）你慢慢说。"
    assert shape_reply(reply, style, "我想先聊聊那段曲子", []) == "我听着。\n你慢慢说。"
    assert shape_reply(reply, style, "我们来演一段虚构故事吧", []) == reply
