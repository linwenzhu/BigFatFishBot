"""Exercise the pinned native compiler concurrently without a model or production data."""

import argparse
import asyncio
import json
from pathlib import Path

from bigfatfish.conversation import GenerationRequest
from bigfatfish.conversation_context import ConversationContext, snapshot
from bigfatfish.persona.prompt import BASE_RULES
from bigfatfish.sillytavern import SillyTavernRuntime

from .cards import original


def turn(role, marker, question, *, structured):
    persona = original(role)
    history = [(1, f"前文提到{marker}", f"听到了{marker}")]
    context = ConversationContext(
        snapshot(persona, question, history, lambda _: False),
        tuple(history),
        ((1, "用户确认", "资料", f"私有记忆-{marker}"),),
        (f"本机工具证据-{marker}",),
        json.dumps({"当前认识": f"角色状态-{marker}"}, ensure_ascii=False),
        (),
        BASE_RULES,
        '输出 JSON 对象 {"reply":"角色回复"}。' if structured else "",
        False,
        f"作者表达提示-{marker}",
    )
    return GenerationRequest(
        marker,
        persona.id,
        persona.version,
        f"turn-{marker}",
        question,
        frozenset(),
        lambda _: [],
        900,
        {},
        False,
        False,
        structured,
        "chat",
        context,
    )


async def smoke(runtime):
    topics = (
        ("taffy", "scope-041", "聊聊时光机", False),
        ("taffy", "scope-042", "聊聊科学与灵媒", False),
        ("vera", "scope-043", "后来匿名音乐论坛怎么样？", True),
    )
    jobs = [
        turn(role, marker, question, structured=structured)
        for role, marker, question, structured in topics
    ]
    rows = await asyncio.gather(
        *(
            runtime.compose(job, structured)
            for job, (_, _, _, structured) in zip(jobs, topics, strict=True)
        )
    )
    browser = runtime.browser
    assert browser and browser.is_connected() and not browser.contexts
    for job, messages in zip(jobs, rows, strict=True):
        context = job.context
        parts = "\n".join(row["content"] for row in messages)
        assert job.text in parts and all(
            f"{prefix}-{job.user}" in parts
            for prefix in ("私有记忆", "本机工具证据", "角色状态", "作者表达提示")
        )
        assert all(f"私有记忆-{peer.user}" not in parts for peer in jobs if peer != job)
        assert context and any(row.get("name") == "example_assistant" for row in messages)
        if job.persona == "ace_taffy":
            assert any(item.text in parts for item in context.persona.knowledge)
    await runtime.compose(jobs[0], False)
    assert browser is runtime.browser and not browser.contexts
    print("4 native compositions, 3 isolated scopes, 2 personas, 1 shared browser, 0 model calls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--chromium", type=Path, required=True)
    args = parser.parse_args()

    async def run():
        runtime = SillyTavernRuntime(args.url, args.chromium, 3)
        try:
            await smoke(runtime)
        finally:
            await runtime.close()

    asyncio.run(run())


if __name__ == "__main__":
    main()
