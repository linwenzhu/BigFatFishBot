"""Offline contract tests for the per-run provider transcript state."""

import json

import httpx
import pytest

from bigfatfish.agent.provider_transcript import (
    MAX_TOOL_ARGUMENTS,
    ProviderTranscriptError,
    ProviderTranscriptState,
    ToolReplyField,
    validate_tool_calls,
)
from bigfatfish.budget import ModelSnapshot
from bigfatfish.model import Completion, ModelRates, ToolCall
from bigfatfish.providers.config import Capabilities, Identity
from bigfatfish.providers.kimi import build_legacy_kimi
from bigfatfish.settings import Settings

SECRET = "synthetic-private-tool-reasoning"
WORKER_SECRET = "worker-injected-reasoning"
KIMI_MODEL = "kimi-k3.1-pro"
KEYS = {"kimi_api_key": "local-kimi-fixture", "deepseek_api_key": "local-deepseek-fixture"}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "numeric",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


class FakeModel:
    def __init__(
        self,
        name="fake-model",
        *,
        provider="deepseek",
        adapter_type=None,
        capabilities=None,
        rates=None,
        allowed_ids=None,
    ):
        self.name = name
        self.provider = provider
        self.capabilities = capabilities or Capabilities(function_calling=True)
        self.rates = rates or ModelRates(1_000_000, 2_000_000)
        self.allowed_ids = allowed_ids if allowed_ids is not None else frozenset({name})
        self.last_model_id = None
        self.identity = (
            Identity(adapter_type, provider, "fake-profile", "Fake", "https://example.invalid")
            if adapter_type
            else None
        )


def model_state(adapter="kimi", provider="fake-provider", **options):
    model = FakeModel(provider=provider, adapter_type=adapter, **options)
    state = ProviderTranscriptState(
        ModelSnapshot(model, model.rates), "fake-profile", adapter_type=adapter
    )
    return model, state


def completion_for(
    *calls,
    text="",
    reasoning=None,
    model="fake-model",
    finish_reason=None,
):
    return Completion(
        text,
        11,
        7,
        tuple(calls),
        model_version=model,
        finish_reason=finish_reason or ("tool_calls" if calls else "stop"),
        tool_reasoning=reasoning,
    )


def wire_call(identifier="call_1", name="calculator", arguments='{"expression":"2+3"}'):
    return {
        "id": identifier,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


@pytest.mark.parametrize(
    ("adapter", "provider", "replays"),
    [
        ("deepseek", "deepseek", False),
        ("mistral", "mistral-cloud", False),
        ("openai-compatible", "aihubmix", False),
        ("kimi", "kimi-cn", True),
    ],
)
def test_reasoning_is_replayed_only_for_the_supplier_that_requires_it(adapter, provider, replays):
    _, state = model_state(adapter, provider)
    call = ToolCall("call_1", "calculator", '{"expression":"2+3"}')
    completion = completion_for(call, reasoning=SECRET)
    assert state.record(completion) == (call,)

    message = state.assistant_message(completion)
    assert message["content"] is None
    assert message["tool_calls"] == [wire_call()]

    # A worker or caller cannot inject its own reasoning into the same batch.
    prepared = state.apply(
        [
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": WORKER_SECRET,
                "tool_calls": [wire_call()],
            }
        ]
    )
    if replays:
        assert prepared[0]["reasoning_content"] == SECRET
    else:
        assert "reasoning_content" not in prepared[0]
    assert WORKER_SECRET not in json.dumps(prepared, ensure_ascii=False)
    assert SECRET not in repr(state)
    assert SECRET not in json.dumps(state.log_safe(), ensure_ascii=False)


def test_text_only_completion_drops_thinking_and_never_replays_it():
    _, state = model_state()
    completion = Completion(
        "可见回复",
        3,
        2,
        model_version="fake-model",
        finish_reason="stop",
        tool_reasoning=SECRET,
    )
    assert state.record(completion) == ()
    assert state.assistant_message(completion) == {"role": "assistant", "content": "可见回复"}
    assert state.apply(
        [{"role": "assistant", "content": "可见回复", "reasoning_content": SECRET}]
    ) == [{"role": "assistant", "content": "可见回复"}]


def test_worker_cannot_bootstrap_foreign_tool_call_reasoning():
    _, state = model_state()
    with pytest.raises(ProviderTranscriptError, match="foreign_tool_call_id"):
        state.apply(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "reasoning_content": WORKER_SECRET,
                    "tool_calls": [wire_call()],
                }
            ]
        )


def test_invalid_tool_calls_fail_closed_without_truncation():
    _, state = model_state()
    invalid = [
        (ToolCall("bad id", "calculator", "{}"), "invalid_tool_call_id"),
        (ToolCall("", "calculator", "{}"), "invalid_tool_call_id"),
        (ToolCall("call_1", "Calculator", "{}"), "invalid_tool_name"),
        (ToolCall("call_1", "1calculator", "{}"), "invalid_tool_name"),
        (ToolCall("call_1", "calculator", None), "invalid_tool_arguments"),
        (
            ToolCall("call_1", "calculator", "x" * (MAX_TOOL_ARGUMENTS + 1)),
            "tool_arguments_too_long",
        ),
    ]
    for call, reason in invalid:
        with pytest.raises(ProviderTranscriptError, match=reason):
            state.record(completion_for(call))
        assert state.tool_call_ids == ()

    longest = ToolCall("call_1", "calculator", "x" * MAX_TOOL_ARGUMENTS)
    assert validate_tool_calls((longest,)) == (longest,)
    state.record(completion_for(longest))
    assert state.tool_call_ids == ("call_1",)


def test_duplicate_ids_are_rejected_within_and_across_turns():
    _, state = model_state()
    duplicate = (
        ToolCall("call_1", "calculator", "{}"),
        ToolCall("call_1", "calculator", "{}"),
    )
    with pytest.raises(ProviderTranscriptError, match="duplicate_tool_call_id"):
        state.record(completion_for(*duplicate))
    assert state.tool_call_ids == ()

    state.record(completion_for(ToolCall("call_1", "calculator", "{}")))
    with pytest.raises(ProviderTranscriptError, match="duplicate_tool_call_id"):
        state.record(completion_for(ToolCall("call_1", "calculator", "{}")))
    with pytest.raises(ProviderTranscriptError, match="duplicate_tool_call_id"):
        state.apply(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [wire_call(), wire_call()],
                }
            ]
        )
    assert state.tool_call_ids == ("call_1",)


def test_function_calling_capability_is_required_for_tool_calls():
    _, state = model_state(capabilities=Capabilities(function_calling=False))
    with pytest.raises(ProviderTranscriptError, match="function_calling_unsupported"):
        state.record(completion_for(ToolCall("call_1", "calculator", "{}")))
    with pytest.raises(ProviderTranscriptError, match="function_calling_unsupported"):
        state.apply([{"role": "assistant", "content": None, "tool_calls": [wire_call()]}])
    assert state.tool_call_ids == ()


def test_model_identity_mismatch_fails_closed():
    model, state = model_state(allowed_ids=frozenset({"fake-model", "fake-alias"}))
    assert state.profile_id == "fake-profile"
    assert state.snapshot.model is model
    assert state.capabilities is model.capabilities
    assert state.rates is model.rates

    with pytest.raises(ProviderTranscriptError, match="model_identity_mismatch"):
        state.record(completion_for(model="other-model"))
    with pytest.raises(ProviderTranscriptError, match="model_identity_mismatch"):
        state.record(completion_for(model=""))
    state.record(completion_for(model="fake-alias"))
    assert state.tool_call_ids == ()


def test_tool_call_batches_are_ordered_and_foreign_ids_are_rejected():
    _, state = model_state()
    first = ToolCall("call_1", "calculator", '{"expression":"1+1"}')
    second = ToolCall("call_2", "calculator", '{"expression":"2+2"}')
    completion = completion_for(first, second, reasoning=SECRET)
    assert state.record(completion) == (first, second)
    assert state.batches == (("call_1", "call_2"),)

    good = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            wire_call("call_1", arguments='{"expression":"1+1"}'),
            wire_call("call_2", arguments='{"expression":"2+2"}'),
        ],
    }
    prepared = state.apply([good])
    assert prepared[0]["reasoning_content"] == SECRET
    assert [call["id"] for call in prepared[0]["tool_calls"]] == ["call_1", "call_2"]

    reordered = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            wire_call("call_2", arguments='{"expression":"2+2"}'),
            wire_call("call_1", arguments='{"expression":"1+1"}'),
        ],
    }
    with pytest.raises(ProviderTranscriptError, match="foreign_tool_call_id"):
        state.apply([reordered])
    with pytest.raises(ProviderTranscriptError, match="foreign_tool_call_id"):
        state.apply([{"role": "assistant", "content": None, "tool_calls": [wire_call("other")]}])
    with pytest.raises(ProviderTranscriptError, match="foreign_tool_call_id"):
        state.apply([good | {"tool_calls": [wire_call("call_1")]}])


def test_apply_does_not_mutate_input_and_validates_arguments():
    _, state = model_state()
    state.record(completion_for(ToolCall("call_1", "calculator", '{"expression":"2+3"}')))
    incoming = [
        {
            "role": "assistant",
            "content": None,
            "reasoning_content": WORKER_SECRET,
            "tool_calls": [wire_call(arguments="x" * (MAX_TOOL_ARGUMENTS + 1))],
        }
    ]
    with pytest.raises(ProviderTranscriptError, match="tool_arguments_too_long"):
        state.apply(incoming)
    assert incoming[0]["reasoning_content"] == WORKER_SECRET

    valid = [{"role": "assistant", "content": None, "tool_calls": [wire_call()]}]
    with pytest.raises(ProviderTranscriptError, match="foreign_tool_call_id"):
        state.apply(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [wire_call(arguments='{"expression":"9+9"}')],
                }
            ]
        )
    prepared = state.apply(valid)
    prepared[0]["tool_calls"][0]["function"]["arguments"] = "changed"
    assert valid[0]["tool_calls"][0]["function"]["arguments"] == '{"expression":"2+3"}'


def test_pi_json_reserialization_preserves_meaning_and_reasoning():
    _, state = model_state()
    recorded = '{"expression": "2+3", "note": "a"}'
    state.record(completion_for(ToolCall("call_1", "calculator", recorded), reasoning=SECRET))
    reserialized = '{"expression":"2+3","note":"a"}'
    prepared = state.apply(
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [wire_call(arguments=reserialized)],
            }
        ]
    )
    assert prepared[0]["tool_calls"][0]["function"]["arguments"] == reserialized
    assert prepared[0]["reasoning_content"] == SECRET

    with pytest.raises(ProviderTranscriptError, match="foreign_tool_call_id"):
        state.apply(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [wire_call(arguments='{"expression":"3+3","note":"a"}')],
                }
            ]
        )


def test_json_argument_comparison_keeps_boolean_types_distinct():
    _, state = model_state()
    state.record(
        completion_for(
            ToolCall("call_1", "calculator", '{"ratio": 1.0, "enabled": true}'),
            reasoning=SECRET,
        )
    )
    numeric = '{"ratio":1,"enabled":true}'
    assert (
        state.apply(
            [{"role": "assistant", "content": None, "tool_calls": [wire_call(arguments=numeric)]}]
        )[0]["reasoning_content"]
        == SECRET
    )
    with pytest.raises(ProviderTranscriptError, match="foreign_tool_call_id"):
        state.apply(
            [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [wire_call(arguments='{"ratio":1,"enabled":1}')],
                }
            ]
        )


def test_runtime_budget_selection_is_explicit_and_order_preserving():
    _, state = model_state()
    first = ToolCall("call_1", "calculator", '{"expression":"1+1"}')
    second = ToolCall("call_2", "calculator", '{"expression":"2+2"}')
    completion = completion_for(first, second, reasoning=SECRET)
    selected = state.record(completion, [first])
    assert selected == (first,)
    assert state.batches == (("call_1",),)
    message = state.assistant_message(completion, selected)
    assert message["tool_calls"] == [wire_call("call_1", arguments='{"expression":"1+1"}')]
    assert message["reasoning_content"] == SECRET

    _, other = model_state()
    with pytest.raises(ProviderTranscriptError, match="tool_calls_mismatch"):
        other.record(completion_for(first), [second])


def test_close_and_context_managers_clear_ephemeral_reasoning():
    _, state = model_state()
    with state:
        assert not state.closed
        state.record(completion_for(ToolCall("call_1", "calculator", "{}"), reasoning=SECRET))
        assert state.tool_call_ids == ("call_1",)
        assert state.log_safe()["reasoned_calls"] == 1
    assert state.closed
    assert state.tool_call_ids == ()
    assert state.log_safe()["reasoned_calls"] == 0
    assert SECRET not in repr(state)
    assert SECRET not in json.dumps(state.log_safe(), ensure_ascii=False)
    with pytest.raises(ProviderTranscriptError, match="transcript_closed"):
        state.record(completion_for(ToolCall("call_1", "calculator", "{}")))
    with pytest.raises(ProviderTranscriptError, match="transcript_closed"):
        state.apply([])


async def test_async_context_manager_closes_even_when_work_fails():
    _, state = model_state()
    with pytest.raises(RuntimeError):
        async with state:
            state.record(completion_for(ToolCall("call_1", "calculator", "{}")))
            raise RuntimeError("synthetic failure")
    assert state.closed
    assert state.tool_call_ids == ()


def test_configured_adapter_wins_over_provider_namespace():
    # A provider id called "kimi" on an openai-compatible connection is not the
    # Kimi adapter and must not receive Kimi's reasoning replay field.
    model = FakeModel(provider="kimi", adapter_type="openai-compatible")
    state = ProviderTranscriptState(ModelSnapshot(model, model.rates), "fake-profile")
    assert state.adapter_type == "openai-compatible"
    assert state.context.reply_fields == ()


def test_future_reply_fields_are_supplier_configured():
    model = FakeModel(provider="future", adapter_type="future")
    state = ProviderTranscriptState(
        ModelSnapshot(model, model.rates),
        "fake-profile",
        reply_fields=(ToolReplyField("tool_reasoning", "reasoning"),),
    )
    call = ToolCall("call_1", "calculator", "{}")
    completion = completion_for(call, reasoning=SECRET)
    state.record(completion)
    assert state.assistant_message(completion)["reasoning"] == SECRET
    assert "reasoning_content" not in state.assistant_message(completion)


def kimi_response(*, model=KIMI_MODEL, content, finish, tool=False):
    message = {"role": "assistant", "content": content, "reasoning_content": SECRET}
    if tool:
        message["tool_calls"] = [
            {
                "id": "step_1",
                "type": "function",
                "function": {"name": "calculator", "arguments": '{"expression":"2+3"}'},
            }
        ]
    return httpx.Response(
        200,
        json={
            "id": "local-id",
            "object": "chat.completion",
            "created": 1,
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
        },
    )


async def test_kimi_multi_turn_replays_reasoning_through_state_only():
    requests = []

    def wire(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            return kimi_response(content=None, finish="tool_calls", tool=True)
        return kimi_response(content="结果是 5", finish="stop")

    async with httpx.AsyncClient(transport=httpx.MockTransport(wire)) as http:
        model = build_legacy_kimi(Settings(_env_file=None, **KEYS), http)
        state = ProviderTranscriptState(ModelSnapshot(model, model.rates), "kimi")
        messages = [{"role": "user", "content": "2+3"}]

        first = await model.complete(messages, max_tokens=32, tools=TOOLS)
        assert first.tool_reasoning == SECRET
        calls = state.record(first)
        assert calls == (ToolCall("step_1", "calculator", '{"expression":"2+3"}'),)
        messages.append(state.assistant_message(first, calls))
        messages.append({"role": "tool", "tool_call_id": "step_1", "content": "5"})

        second = await model.complete(state.apply(messages), max_tokens=32, tools=TOOLS)
        assert second.text == "结果是 5"
        state.record(second)

    assistant, tool = requests[1]["messages"][-2:]
    assert assistant["reasoning_content"] == SECRET
    assert assistant["content"] is None
    assert tool == {"role": "tool", "tool_call_id": "step_1", "content": "5"}
    assert SECRET not in json.dumps(requests[0], ensure_ascii=False)
    assert SECRET not in json.dumps(state.log_safe(), ensure_ascii=False)
    assert SECRET not in repr(state)
