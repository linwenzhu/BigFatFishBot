import asyncio
import json

import httpx
import pytest

from bigfatfish.model import Completion, DeepSeek, ModelUnavailable


async def test_request_and_usage():
    async def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/chat/completions"
        assert request.headers["Authorization"] == "Bearer fake-key"
        data = json.loads(request.content)
        assert data["model"] == "deepseek-flash"
        assert data["thinking"] == {"type": "disabled"}
        assert data["max_tokens"] == 100
        assert data["messages"] == [{"role": "user", "content": "你好"}]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": "你好，朋友"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        model = DeepSeek("fake-key", "https://example.test", "deepseek-flash", 1, http=http)
        assert await model.complete(
            [{"role": "user", "content": "你好"}], max_tokens=100
        ) == Completion("你好，朋友", 12, 7)


@pytest.mark.parametrize("mode", ["rate", "authentication", "empty", "timeout"])
async def test_failures_are_sanitized(mode):
    async def respond(_: httpx.Request) -> httpx.Response:
        if mode == "timeout":
            await asyncio.sleep(0.05)
        if mode in {"rate", "authentication"}:
            return httpx.Response(429 if mode == "rate" else 401, text="private response")
        return httpx.Response(200, json={"choices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        model = DeepSeek("fake-key", "https://example.test", "deepseek-flash", 0.01, http=http)
        with pytest.raises(ModelUnavailable) as result:
            await model.complete([], max_tokens=100)
        assert "private response" not in str(result.value)
