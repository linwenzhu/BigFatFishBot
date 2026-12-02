"""Compare actual A/B/C request composition with a local DeepSeek transport stub."""

import argparse
import asyncio
import json
import os
from pathlib import Path

from bigfatfish.sillytavern import SillyTavernRuntime

from .cases import Case
from .run import run

ROOT = Path(__file__).resolve().parents[2]
V2 = ROOT / "characters/taffy/v2/ace_taffy.json"

SCENES = (
    ("greeting", "雏草姬报到。你平时玩些什么？", ()),
    ("game", "打副本被队友救了一回，然后又掉线了。", ()),
    ("live", "SC：taffy请用事故播报复盘上句。", (("游戏存档第二次坏了。", "接到你这条。"),)),
    ("idol", "帮雏草姬写一条节日祝福。", ()),
    ("correction", "你刚才这句太像客服。不像塔菲，喵太少了。", (("打游戏卡关了。", "合成前文。"),)),
    ("technical", "为什么手柄会漂移？解释一下原理。", ()),
    ("facts", "今天刚刚开播吗？有官方出处吗？", ()),
    ("singing", "雏草姬今天生日，唱一句生日歌可以吗？", ()),
)


def fixtures():
    return [
        Case(
            id=f"d12-{name}",
            role="taffy",
            scene=name,
            user=text,
            history=previous,
            goal="评估主播与观众的模拟互动及语言辨识度。",
        )
        for name, text, previous in SCENES
    ]


async def compare(origin, chromium, output):
    runtime = SillyTavernRuntime(origin, chromium)
    rows = {}
    try:
        await runtime.probe()
        if runtime.status()["state"] != "ready" or runtime.status()["probe_failures"]:
            raise RuntimeError("Pinned runtime failed identity probe")
        for arm, card, dynamic in (("A", None, False), ("B", V2, False), ("C", V2, True)):
            rows[arm] = await run(
                fixtures(),
                sillytavern=runtime,
                director=False,
                taffy_card=card,
                skill_dynamic=dynamic,
            )
        for arm, records in rows.items():
            for row in records:
                assert row["status"] == "offline_stub" and len(row["requests"]) == 1
                wire = row["requests"][0]["wire"]
                messages = wire["messages"]
                combined = "\n".join(msg["content"] for msg in messages)
                assert any(msg.get("name") == "example_assistant" for msg in messages)
                if arm != "A":
                    for marker in ("自称输出协议", "输出执行协议", "雏草姬", "主播与观众"):
                        assert marker in combined
                    assert "熟悉网友" not in combined
                    assert (
                        "tools/source_refresh" not in combined
                        and "更新 `persona.md`" not in combined
                    )
                assert ("当前表达场景：" in combined) == (arm == "C")
        with output.open("x", encoding="utf-8") as file:
            json.dump({"mode": "mock_transport", "matrix": rows}, file, ensure_ascii=False)
        print("24 native prompts validated across A/B/C, 0 provider calls")
    finally:
        await runtime.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--chromium", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    asyncio.run(compare(args.url, args.chromium, args.output))


if __name__ == "__main__":
    main()
