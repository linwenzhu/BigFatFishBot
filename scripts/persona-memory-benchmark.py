"""Benchmark local retrieval on synthetic Chinese conversations."""

import asyncio
import json
import math
import sqlite3
from statistics import median
from time import perf_counter

from bigfatfish.persona.memory import MemoryBook, recall_terms
from bigfatfish.store import Store

CASES = [
    ("old", "旧事：我们讨论过修复月桥钟楼", "", "记得月桥钟楼怎样吗", ""),
    ("alias", "交接安排：代号叫柳夜灯", "代号", "之前的暗号是什么", ""),
    ("indirect", "我们约定周六一起修理漂木码头", "", "漂木码头什么时候碰头", ""),
    ("follow-up", "博物馆的木鸟标本因为洪水移到盐仓", "", "那后来如何", "木鸟标本的去向"),
    ("retained", "我平时喜欢喝燕麦咖啡", "偏好", "我平时爱喝什么", ""),
    ("new-fact", "星点赛的联络时间改成下周四", "", "上次星点赛把联络时间改成哪天", ""),
    ("paraphrase", "住在海风吹不到的山谷", "住所", "你的落脚处在哪里", ""),
    ("semantic-gap", "天文馆的检票口挪到了停车区", "", "从开车到入场还要绕远路吗", ""),
]


def metrics(ranks, times):
    return {
        "hit_at_1": sum(rank == 1 for rank in ranks),
        "hit_at_3": sum(0 < rank <= 3 for rank in ranks),
        "mrr": round(sum(1 / rank for rank in ranks if rank) / len(ranks), 3),
        "p50_ms": round(median(times), 2),
        "p95_ms": round(sorted(times)[math.ceil(len(times) * 0.95) - 1], 2),
        "case_ranks": {case[0]: rank for case, rank in zip(CASES, ranks, strict=True)},
    }


async def run(size):
    async with Store.open(":memory:") as store:
        await store.register("synthetic")
        await store.register("different-user")
        await store.db.executemany(
            "INSERT INTO memory_items (user_id,persona_id,persona_version,kind,content,fact_key,digest,provenance,created)"
            " VALUES (?, 'default',1,?,?,?,?, 'synthetic',?)",
            [
                ("synthetic", "fact" if key else "event", text, key, str(i), i)
                for i, (_, text, key, _, _) in enumerate(CASES)
            ]
            + [
                (
                    "synthetic",
                    "event",
                    f"第 {i} 条交接笔记：今天整理度量站第 {i % 97} 组表格。",
                    "",
                    str(i),
                    i,
                )
                for i in range(len(CASES), size)
            ]
            + [
                ("different-user", "event", needle, "", str(i), i)
                for i, (_, _, _, needle, _) in enumerate(CASES)
            ],
        )
        # Competing local index uses the same pretokenization and alias dictionary;
        # unicode61 here receives already separated CJK terms.
        started = perf_counter()
        await store.db.execute("CREATE VIRTUAL TABLE recall_fts USING fts5(scope, words)")
        source = await store._rows("SELECT id,user_id,fact_key,content FROM memory_items")
        await store.db.executemany(
            "INSERT INTO recall_fts(rowid,scope,words) VALUES(?,?,?)",
            [
                (i, user.replace("-", ""), " ".join(sorted(recall_terms(f"{k} {v}"))))
                for i, user, k, v in source
            ],
        )
        build_ms = round((perf_counter() - started) * 1000, 2)
        book = MemoryBook(store)

        async def scan(query, previous):
            history = [(0, previous, "")] if previous else []
            return [item.id for item in await book.recall("synthetic", "default", query, history)]

        async def fts(query, previous):
            terms = recall_terms(query + " " + previous)
            match = (
                "scope:synthetic AND words:("
                + " OR ".join(f'"{term}"' for term in sorted(terms))
                + ")"
            )
            return [
                i
                for (i,) in await store._rows(
                    "SELECT rowid FROM recall_fts WHERE recall_fts MATCH ? ORDER BY rank LIMIT 10",
                    (match,),
                )
            ]

        result = {"rows_in_scope": size, "cases": len(CASES), "fts_index_build_ms": build_ms}
        for label, lookup in (("scoped_scan", scan), ("fts5_bm25", fts)):
            timings = []
            ranks = []
            for i, (_, _, _, query, previous) in enumerate(CASES, 1):
                for _ in range(8):
                    started = perf_counter()
                    found = await lookup(query, previous)
                    timings.append((perf_counter() - started) * 1000)
                    assert not any(identifier > size for identifier in found)
                ranks.append(found.index(i) + 1 if i in found else 0)
            result[label] = metrics(ranks, timings)
        return result


async def main():
    print(
        json.dumps(
            {
                "sqlite": sqlite3.sqlite_version,
                "benchmarks": [await run(size) for size in (1000, 10000)],
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
