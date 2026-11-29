import asyncio

from bigfatfish.dispatcher import Dispatcher
from bigfatfish.messages import Message, split_text


def message(sender, key, text, reply, *, account="bot"):
    return Message(
        channel="test",
        account=account,
        sender=sender,
        message_id=key,
        text=text,
        reply=reply,
    )


async def noop(text, part):
    pass


def test_utf8_chunking_and_truncation():
    text = "中文。微信回复🙂\n下一段。结尾"
    chunks = split_text(text, 16, 12)
    assert all(len(chunk.encode()) <= 16 for chunk in chunks)
    assert "".join(chunks).replace("\n", "") == text.replace("\n", "")
    truncated = split_text(text, 16, 2)
    assert len(truncated) == 2
    assert truncated[-1].endswith("…")


async def test_batch_and_command_order_with_parallel_users():
    first_started = asyncio.Event()
    second_handled = asyncio.Event()
    release = asyncio.Event()
    processed = []

    async def handle(batch):
        texts = [item.text for item in batch]
        if batch[0].sender == "friend":
            second_handled.set()
        elif texts[0] == "one":
            first_started.set()
            await release.wait()
        processed.append(texts)

    dispatcher = Dispatcher(handle, 16, 0)
    first = await dispatcher.submit(message("me", "1", "one", noop))
    merged = await dispatcher.submit(message("me", "2", "two", noop))
    command = await dispatcher.submit(message("me", "3", "/reset", noop))
    fourth = await dispatcher.submit(message("me", "4", "four", noop))
    await dispatcher.submit(message("friend", "1", "separate", noop))
    async with asyncio.timeout(2):
        await first_started.wait()
        await second_handled.wait()
        assert not command.done()
        release.set()
        assert all(await asyncio.gather(first, merged, command, fourth))
    await dispatcher.close(1)
    assert processed == [["separate"], ["one", "two"], ["/reset"], ["four"]]
    assert not dispatcher.lanes


async def test_failed_message_is_reported_and_lane_continues():
    async def handle(batch):
        if batch[0].text == "/fail":
            raise RuntimeError("mock failure")

    dispatcher = Dispatcher(handle, 4, 0)
    failed = await dispatcher.submit(message("same", "1", "/fail", noop))
    successful = await dispatcher.submit(message("same", "2", "/status", noop))
    assert await failed is False
    assert await successful is True
    await dispatcher.close(1)
