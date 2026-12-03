"""Offline expression retrieval and isolated comparison with synthetic material."""

import argparse
import json
import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter

CONCEPTS = {
    "game": ("开黑", "联机", "组队", "副本", "排位", "翻车", "团灭"),
    "banter": ("反话", "阴阳", "可真会", "谢谢你啊", "故意", "玩梗"),
    "repair": ("拒绝", "不想", "别发", "不用", "改口", "不对", "纠正"),
    "comfort": ("委屈", "撑不住", "难过", "难受", "心累", "想哭", "不想说"),
    "teammate": ("队友", "队长", "见微姐", "回宿舍", "团练", "合练", "排练"),
    "cold_open": ("无聊", "在吗", "不知道聊啥", "怎么那么安静", "没劲", "闲得慌"),
    "bug": ("卡死", "掉帧", "闪退", "崩了", "无响应", "掉线", "黑屏"),
}


@dataclass(frozen=True)
class Expression:
    id: str
    persona: str
    stimulus: str
    approach: str
    split: str = "development"
    source: str = "synthetic"
    version: int = 1


def tokens(text):
    cleaned = unicodedata.normalize("NFKC", text).casefold()
    result = []
    for piece in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", cleaned):
        result.extend(
            (piece[i : i + 2] for i in range(len(piece) - 1))
            if len(piece) > 1 and "\u3400" <= piece[0] <= "\u9fff"
            else (piece,)
        )
    return tuple(dict.fromkeys(result))


def concepts(text):
    return [name for name, words in CONCEPTS.items() if any(word in text for word in words)]


class Index:
    def __init__(self, examples):
        roles = {"vera", "taffy"}
        self.entries = {}
        for example in examples:
            if (
                example.source != "synthetic"
                or example.split not in {"development", "human_rewrite"}
                or example.persona not in roles
                or example.id in self.entries
            ):
                raise ValueError("只接受独立开发集与人工修正集中的合成表达素材")
            self.entries[example.id] = example
        self.db = sqlite3.connect(":memory:")
        for persona in roles:
            self.db.execute(
                f"CREATE VIRTUAL TABLE {persona} USING fts5(id UNINDEXED, lexical, semantic)"
            )
        for item in self.entries.values():
            self.db.execute(
                f"INSERT INTO {item.persona} VALUES (?,?,?)",
                (
                    item.id,
                    " ".join(tokens(item.stimulus)),
                    " ".join(concepts(item.stimulus)),
                ),
            )

    def close(self):
        self.db.close()

    def search(self, persona, current, context=(), *, hybrid=False, limit=3):
        if persona not in {"vera", "taffy"}:
            raise ValueError("需要一个有效人格")
        text = current[:300]
        if hybrid:
            text = " ".join([*(line[:200] for line in context[-2:]), text])
        lexical = tokens(text)[:64]
        alternatives = [f'lexical:"{term}"' for term in lexical]
        if hybrid:
            alternatives.extend(f'semantic:"{name}"' for name in concepts(text))
        if not alternatives:
            return []
        results = self.db.execute(
            f"SELECT id FROM {persona} WHERE {persona} MATCH ? ORDER BY bm25({persona},0,1,5),id LIMIT ?",
            (" OR ".join(alternatives), min(20, max(1, limit))),
        )
        return [self.entries[row[0]] for row in results]


EXAMPLES = (
    Expression("taffy-game", "taffy", "排位团灭，临时组队", "接住游戏事故，用自嘲展开一条新话题"),
    Expression("taffy-banter", "taffy", "哇你可真会，故意玩梗", "用一个轻松反转接梗"),
    Expression(
        "taffy-repair",
        "taffy",
        "这个说法不对，我不想继续了",
        "确认被纠正的点，允许转题",
        "human_rewrite",
    ),
    Expression("taffy-bug", "taffy", "开荒中途黑屏卡死", "短句描述意外，等待确认游戏细节"),
    Expression("taffy-topic", "taffy", "想闲聊，感觉无聊", "主动发一个可轻松拒绝的小话题"),
    Expression("vera-comfort", "vera", "练习之后心累，觉得委屈", "接住感受，等需要时才给建议"),
    Expression("vera-teammate", "vera", "队长，今晚合练结束了", "以熟悉队友的口吻表达轻松关照"),
    Expression(
        "vera-repair", "vera", "我不想说，别发了", "尊重拒绝，允许对方自己恢复话题", "human_rewrite"
    ),
    Expression(
        "vera-banter", "vera", "就一口点心，故意反话开玩笑", "顺着目前关系打趣，不擅自加深关系"
    ),
)
# Inputs are held outside the development index. Expected identifiers are relevance labels.
HOLDOUT = (
    ("H01", "taffy", "兄弟一联机就又翻车", (), "taffy-game"),
    ("H02", "taffy", "谢谢你啊，给我整笑了", (), "taffy-banter"),
    ("H03", "taffy", "不用那种说法", (), "taffy-repair"),
    ("H04", "taffy", "完全黑了", ("刚才一进游戏就掉帧。", "上一局也闪退。"), "taffy-bug"),
    ("H05", "taffy", "怎么这么安静", ("坐着闲得慌。",), "taffy-topic"),
    ("H06", "vera", "有点想哭，先待会儿", (), "vera-comfort"),
    ("H07", "vera", "见微姐，打完招呼先回宿舍了", (), "vera-teammate"),
    ("H08", "vera", "这个先不用，我想换话题", (), "vera-repair"),
    ("H09", "vera", "逗你一下，谢谢你啊", (), "vera-banter"),
)
REGRESSION = ("角色隔离", "未授权来源拒绝", "留出输入不得进入索引", "多轮省略指代", "拒绝与修正")


def compare():
    experiment = Index(EXAMPLES)
    result = {}
    try:
        for name, hybrid in (("fts_bm25", False), ("fts_bm25_concepts", True)):
            started = perf_counter()
            cases = []
            for name_id, role, line, history, expected in HOLDOUT:
                results = [row.id for row in experiment.search(role, line, history, hybrid=hybrid)]
                cases.append(
                    {"id": name_id, "persona": role, "results": results, "expected": expected}
                )
            result[name] = {
                "top_1": sum(row["results"][:1] == [row["expected"]] for row in cases),
                "top_3": sum(row["expected"] in row["results"] for row in cases),
                "ms": round((perf_counter() - started) * 1000, 3),
                "cases": cases,
            }
    finally:
        experiment.close()
    return {
        "fixtures": len(HOLDOUT),
        "development": [asdict(row) for row in EXAMPLES],
        "regression": REGRESSION,
        "results": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    payload = json.dumps(compare(), ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            out.write(payload + "\n")
    else:
        print(payload)


if __name__ == "__main__":
    main()
