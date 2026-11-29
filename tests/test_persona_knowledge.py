from bigfatfish.persona.config import Persona
from bigfatfish.persona.knowledge import KnowledgeIndex


def test_colloquial_implied_and_followup_retrieval():
    persona = Persona.model_validate(
        {
            "id": "retrieval-test",
            "name": "临时测试",
            "profile": {
                "world": {
                    "origin": {"label": "故乡", "text": "角色在椰林岛长大。"},
                    "past": {"label": "往事", "text": "角色曾见过低潮时的星形海石。"},
                },
                "identity": {"job": {"label": "职业", "text": "角色在气象站绘制天气地图。"}},
                "lifestyle": {"hobby": {"label": "兴趣", "text": "角色收集透明旧纽扣。"}},
                "appearance": {"coat": {"label": "服饰", "text": "角色身着灰色短外套。"}},
            },
        }
    )
    queries = [
        ("你是哪里人啊", "world.origin"),
        ("靠什么吃饭呀", "identity.job"),
        ("你会咋消磨时间", "lifestyle.hobby"),
        ("平常穿啥", "appearance.coat"),
    ]
    index = KnowledgeIndex(persona)

    def hits(mode):
        results = [index.search(question, mode=mode) for question, _ in queries]
        return sum(
            bool(rows) and rows[0].source == expected
            for rows, (_, expected) in zip(results, queries, strict=True)
        )

    assert hits("hybrid") == 4
    assert hits("bm25") < hits("hybrid") and hits("keywords") < hits("hybrid")
    assert index.search("那这个呢", [(1, "你是哪里人啊", "虚构回答")])[0].source == "world.origin"


def test_long_source_can_match_a_fact_near_the_end():
    persona = Persona.model_validate(
        {
            "id": "retrieval-test",
            "name": "测试",
            "profile": {
                "world": {"details": {"label": "往事", "text": "日常背景。" * 280 + "红绸博物馆。"}}
            },
        }
    )
    rows = KnowledgeIndex(persona).search("红绸博物馆在哪里")
    assert rows[0].source != "world.details" and "红绸博物馆" in rows[0].text
