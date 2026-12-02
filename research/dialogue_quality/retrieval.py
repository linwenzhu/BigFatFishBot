"""Evaluate TAFFY's existing selector against synthetic social-intent labels."""

import json

from bigfatfish.persona.prompt import dialogue_examples

from .cards import original

TAFFY_PROBES = (
    ("casual", "外卖送来两双筷子，可我点的是披萨。", "pickup-a-detail"),
    ("irony", "太体贴啦，包装上我数出八圈封条。", "pickup-a-detail"),
    ("self_mockery", "我给敌人加满了血，我这操作真是天纵奇才。", "own-goal"),
    ("game_feel", "我按一下跳跃，人物像欠我半秒似的。", "game-feel"),
    ("game_map", "地图上有条路看起来能绕过所有怪。", "game-map"),
    ("complaint", "新手引导又说没读完，可我只是想吐槽。", "light-complaint"),
    ("share", "给墙上挂了张我自己剪出来的纸画。", "shared-creation"),
    ("serious", "我昨天撑着没说，今天想认真聊聊。", "serious-listening"),
    ("no_lecture", "没讲完就被笑了。先别拿这件事逗我。", "serious-listening"),
    ("boundary", "我今晚没有精力，活动先不约了。", "soft-refusal"),
    ("repair", "我刚刚不是那个意思，但你那句挺伤人的。", "misunderstanding"),
    ("new_topic", "好啦，换个脑子。想聊点别的。", "share-a-topic"),
)


def measure() -> dict:
    role = original("taffy")
    assert role.roleplay is not None
    results = []
    for context, user, target in TAFFY_PROBES:
        _, examples = dialogue_examples(role.roleplay, user, [])
        selected = [entry.source.rsplit(".", 1)[-1] for entry in examples]
        results.append(
            {"intent_label": context, "expected_example": target, "selected_examples": selected}
        )
    return {
        "source": "tracked synthetic TAFFY v1 examples",
        "method": "current keyword and lexical selector",
        "top2_hits": sum(row["expected_example"] in row["selected_examples"] for row in results),
        "cases": results,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), ensure_ascii=False, indent=2))
