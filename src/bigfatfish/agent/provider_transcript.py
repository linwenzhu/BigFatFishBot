"""Per-run, in-memory provider transcript state for the live tool loop.

Some suppliers require an assistant tool-call message to carry a private
provider field that is not ordinary visible text.  Kimi, for example, needs
``reasoning_content`` replayed with the assistant message on the next turn.
That value is only valid for the run and provider that produced it.

This module keeps such values ephemeral:

* :class:`ProviderTranscriptState` captures an immutable
  :class:`ModelSnapshot`, profile id, adapter/provider name, capabilities and
  rates when a run starts.
* :meth:`ProviderTranscriptState.record` accepts only a trusted
  :class:`~bigfatfish.model.Completion`, validates every tool call exactly as
  the runtime does, and stores supplier reply fields keyed by validated
  ``tool_call_id``.
* :meth:`ProviderTranscriptState.apply` prepares outgoing messages.  It strips
  any caller/worker supplied thinking fields and restores only the fields the
  captured provider adapter explicitly requires.
* :meth:`ProviderTranscriptState.close` (or the sync/async context manager)
  drops all captured values.

Reasoning is never part of :meth:`log_safe`, ``repr`` or any other public
snapshot.  Nothing in this module writes to disk.

Integration sketch::

    transcript = ProviderTranscriptState(budget.snapshot(model), profile_id)
    completion = await request(...)
    calls = transcript.record(completion)
    messages.append(transcript.assistant_message(completion, calls))
    ...
    wire_messages = transcript.apply(messages)

For the Pi callback, apply the state to the converted Pi transcript before
calling the model and record the resulting Completion afterwards.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..budget import ModelSnapshot
from ..model import Completion, ModelRates, ToolCall
from ..providers.config import Capabilities

# Same contract as AgentRuntime.plan; values are validated, never rewritten.
TOOL_CALL_ID = re.compile(r"[\w-]{1,96}")
TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
MAX_TOOL_ARGUMENTS = 1600

# Thinking belongs to the live provider exchange and must never leak into text.
THINKING_FIELDS = frozenset(
    {"reasoning", "reasoning_content", "reasoning_details", "thinking", "tool_reasoning"}
)
THINKING_BLOCK_TYPES = frozenset({"reasoning", "redacted_thinking", "thinking"})


class ProviderTranscriptError(ValueError):
    """A transcript value failed closed validation."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ToolReplyField:
    """Map one trusted Completion attribute to one provider wire field."""

    source: str
    wire: str


# Supplier-specific fields replayed on assistant tool-call messages.  Only the
# Kimi adapter currently emits ``tool_reasoning``; compatible providers such as
# DeepSeek, Mistral and AIHubMix must not receive it.
TOOL_REPLY_FIELDS: dict[str, tuple[ToolReplyField, ...]] = {
    "kimi": (ToolReplyField("tool_reasoning", "reasoning_content"),),
}


@dataclass(frozen=True)
class ProviderTranscriptContext:
    """The run's frozen provider/model identity and transport contract."""

    snapshot: ModelSnapshot
    provider: str
    adapter_type: str
    profile_id: str
    model_ids: frozenset[str]
    capabilities: Capabilities
    rates: ModelRates
    reply_fields: tuple[ToolReplyField, ...]


def validate_tool_calls(calls: Sequence[ToolCall]) -> tuple[ToolCall, ...]:
    """Validate one provider tool-call batch with the runtime's existing limits.

    Returns the original calls unchanged.  Anything unsafe raises instead of
    being truncated or replaced.
    """
    if isinstance(calls, (str, bytes)) or not isinstance(calls, Sequence):
        raise ProviderTranscriptError("invalid_tool_call")
    validated: list[ToolCall] = []
    seen: set[str] = set()
    for call in calls:
        if not isinstance(call, ToolCall):
            raise ProviderTranscriptError("invalid_tool_call")
        if not isinstance(call.id, str) or not TOOL_CALL_ID.fullmatch(call.id):
            raise ProviderTranscriptError("invalid_tool_call_id")
        if not isinstance(call.name, str) or not TOOL_NAME.fullmatch(call.name):
            raise ProviderTranscriptError("invalid_tool_name")
        if not isinstance(call.arguments, str):
            raise ProviderTranscriptError("invalid_tool_arguments")
        if len(call.arguments) > MAX_TOOL_ARGUMENTS:
            raise ProviderTranscriptError("tool_arguments_too_long")
        if call.id in seen:
            raise ProviderTranscriptError("duplicate_tool_call_id")
        seen.add(call.id)
        validated.append(call)
    return tuple(validated)


def _identity_value(model, name: str) -> str | None:
    identity = getattr(model, "identity", None)
    value = getattr(identity, name, None) if identity is not None else None
    return value if isinstance(value, str) and value else None


def _resolved_provider(model) -> str:
    for value in (
        _identity_value(model, "provider_id"),
        getattr(model, "provider", None),
        _identity_value(model, "adapter_type"),
    ):
        if isinstance(value, str) and value:
            return value
    return "unknown"


def _resolved_adapter(model) -> str:
    for value in (_identity_value(model, "adapter_type"), getattr(model, "provider", None)):
        if isinstance(value, str) and value:
            return value
    return "unknown"


def _reply_fields(
    model, adapter: str, provider: str, *, explicit_adapter: bool
) -> tuple[ToolReplyField, ...]:
    # A configured profile has an adapter type, so its provider id is only a
    # display namespace.  Legacy models have no identity and identify by name.
    supplier = adapter if explicit_adapter or _identity_value(model, "adapter_type") else provider
    return tuple(TOOL_REPLY_FIELDS.get(supplier, ()))


def _model_ids(model) -> frozenset[str]:
    values = getattr(model, "allowed_ids", None)
    allowed = (
        {value for value in values if isinstance(value, str) and value}
        if isinstance(values, (set, frozenset, list, tuple))
        else set()
    )
    name = getattr(model, "name", None)
    if isinstance(name, str) and name:
        allowed.add(name)
    return frozenset(allowed)


def _wire_tool_calls(value: Any) -> tuple[ToolCall, ...]:
    """Validate a Chat Completions ``tool_calls`` value without rewriting it."""
    if not isinstance(value, list):
        raise ProviderTranscriptError("invalid_tool_call")
    calls: list[ToolCall] = []
    for row in value:
        if not isinstance(row, Mapping):
            raise ProviderTranscriptError("invalid_tool_call")
        function = row.get("function")
        if not isinstance(function, Mapping):
            raise ProviderTranscriptError("invalid_tool_call")
        identifier = row.get("id")
        name = function.get("name")
        arguments = function.get("arguments")
        if row.get("type", "function") != "function":
            raise ProviderTranscriptError("invalid_tool_call")
        if not isinstance(identifier, str):
            raise ProviderTranscriptError("invalid_tool_call_id")
        if not isinstance(name, str):
            raise ProviderTranscriptError("invalid_tool_name")
        if not isinstance(arguments, str):
            raise ProviderTranscriptError("invalid_tool_arguments")
        calls.append(ToolCall(identifier, name, arguments))
    return validate_tool_calls(calls)


def _wire_tool_call(call: ToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": call.arguments},
    }


def _json_equal(left: Any, right: Any) -> bool:
    """Compare JSON values while keeping booleans distinct from numbers.

    JSON has one number type, so ``1`` and ``1.0`` are equivalent; Pi's
    JavaScript round-trip may normalize them.  Everything else must match.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _json_equal(item, right[key]) for key, item in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _json_equal(first, second) for first, second in zip(left, right, strict=True)
        )
    return left == right


def _same_arguments(left: str, right: str) -> bool:
    if left == right:
        return True
    try:
        return _json_equal(json.loads(left), json.loads(right))
    except (TypeError, ValueError):
        return False


def _same_calls(left: tuple[ToolCall, ...], right: tuple[ToolCall, ...]) -> bool:
    """Match a replayed batch without silently changing a tool call.

    Pi converts tool-call arguments to an object and serializes them again, so
    whitespace/key order may differ from the provider's original string.  The
    JSON meaning must be identical; a different name, id or value is rejected.
    """
    return len(left) == len(right) and all(
        first.id == second.id
        and first.name == second.name
        and _same_arguments(first.arguments, second.arguments)
        for first, second in zip(left, right, strict=True)
    )


def _clean_content(value: Any) -> Any:
    if not isinstance(value, list):
        return value
    blocks: list[Any] = []
    for block in value:
        if not isinstance(block, Mapping):
            blocks.append(block)
            continue
        if block.get("type") in THINKING_BLOCK_TYPES:
            continue
        blocks.append({key: item for key, item in block.items() if key not in THINKING_FIELDS})
    return blocks


def _selected_calls(
    completion: Completion, calls: Sequence[ToolCall] | None
) -> tuple[ToolCall, ...]:
    available = validate_tool_calls(completion.tool_calls)
    selected = available if calls is None else validate_tool_calls(calls)
    if selected != tuple(call for call in available if call in selected):
        raise ProviderTranscriptError("tool_calls_mismatch")
    return selected


def _sanitized_message(message: Mapping[str, Any]) -> dict[str, Any]:
    row = {key: value for key, value in message.items() if key not in THINKING_FIELDS}
    if "content" in row:
        row["content"] = _clean_content(row["content"])
    if row.get("role") == "assistant":
        # Normal assistant text never carries hidden reasoning, even when the
        # caller or a worker injected it into this message.
        for key in THINKING_FIELDS:
            row.pop(key, None)
    return row


class ProviderTranscriptState:
    """Mutable, per-run state with a frozen start identity.  Never persisted."""

    def __init__(
        self,
        snapshot: ModelSnapshot,
        profile_id: str,
        *,
        adapter_type: str | None = None,
        reply_fields: Sequence[ToolReplyField] | None = None,
    ) -> None:
        if not isinstance(snapshot, ModelSnapshot):
            raise TypeError("snapshot must be a ModelSnapshot")
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise ProviderTranscriptError("invalid_profile_id")
        model = snapshot.model
        adapter = adapter_type or _resolved_adapter(model)
        provider = _resolved_provider(model)
        fields = (
            tuple(reply_fields)
            if reply_fields is not None
            else _reply_fields(model, adapter, provider, explicit_adapter=adapter_type is not None)
        )
        if any(not isinstance(field, ToolReplyField) for field in fields):
            raise ProviderTranscriptError("invalid_tool_reply_fields")
        wires = [field.wire for field in fields]
        if len(wires) != len(set(wires)):
            raise ProviderTranscriptError("conflicting_tool_reply_fields")
        self._context = ProviderTranscriptContext(
            snapshot=snapshot,
            provider=provider,
            adapter_type=adapter,
            profile_id=profile_id,
            model_ids=_model_ids(model),
            capabilities=getattr(model, "capabilities", None) or Capabilities(),
            rates=snapshot.rates,
            reply_fields=fields,
        )
        self._seen: set[str] = set()
        self._batches: list[tuple[ToolCall, ...]] = []
        self._reply: dict[str, dict[str, str]] = {}
        self._closed = False

    # -- frozen start metadata -------------------------------------------------

    @property
    def context(self) -> ProviderTranscriptContext:
        return self._context

    @property
    def snapshot(self) -> ModelSnapshot:
        return self._context.snapshot

    @property
    def model(self):
        return self._context.snapshot.model

    @property
    def provider(self) -> str:
        return self._context.provider

    @property
    def adapter_type(self) -> str:
        return self._context.adapter_type

    @property
    def profile_id(self) -> str:
        return self._context.profile_id

    @property
    def capabilities(self) -> Capabilities:
        return self._context.capabilities

    @property
    def rates(self) -> ModelRates:
        return self._context.rates

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def tool_call_ids(self) -> tuple[str, ...]:
        return tuple(call.id for batch in self._batches for call in batch)

    @property
    def batches(self) -> tuple[tuple[str, ...], ...]:
        return tuple(tuple(call.id for call in batch) for batch in self._batches)

    # -- lifecycle -------------------------------------------------------------

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._seen.clear()
        self._batches.clear()
        self._reply.clear()

    def __enter__(self) -> ProviderTranscriptState:
        self._ensure_open()
        return self

    def __exit__(self, *_error) -> None:
        self.close()

    async def __aenter__(self) -> ProviderTranscriptState:
        self._ensure_open()
        return self

    async def __aexit__(self, *_error) -> None:
        self.close()

    def _ensure_open(self) -> None:
        if self._closed:
            raise ProviderTranscriptError("transcript_closed")

    # -- recording -------------------------------------------------------------

    def record(
        self, completion: Completion, calls: Sequence[ToolCall] | None = None
    ) -> tuple[ToolCall, ...]:
        """Validate and retain this completion's supplier reply fields.

        An optional ``calls`` selection supports the runtime's budget cap; it
        must preserve the Completion's call order and cannot invent or replace
        a call.  Only values received from the trusted Completion are accepted.
        A completion without tool calls is a no-op for reasoning: visible text
        is the only assistant content that may follow it.
        """
        self._ensure_open()
        if not isinstance(completion, Completion):
            raise ProviderTranscriptError("invalid_completion")
        self._check_model_identity(completion)
        calls = _selected_calls(completion, calls)
        if calls and not self.capabilities.function_calling:
            raise ProviderTranscriptError("function_calling_unsupported")
        identifiers = tuple(call.id for call in calls)
        duplicates = self._seen.intersection(identifiers)
        if duplicates:
            raise ProviderTranscriptError("duplicate_tool_call_id")
        if not calls:
            return ()
        values: dict[str, str] = {}
        for field in self._context.reply_fields:
            value = getattr(completion, field.source, None)
            if value is None:
                continue
            if not isinstance(value, str):
                raise ProviderTranscriptError("invalid_tool_reply_field")
            values[field.wire] = value
        if values:
            for identifier in identifiers:
                self._reply[identifier] = dict(values)
        self._seen.update(identifiers)
        self._batches.append(calls)
        return calls

    def assistant_message(
        self, completion: Completion, calls: Sequence[ToolCall] | None = None
    ) -> dict[str, Any]:
        """Build the assistant wire message for an already recorded completion."""
        self._ensure_open()
        if not isinstance(completion, Completion):
            raise ProviderTranscriptError("invalid_completion")
        self._check_model_identity(completion)
        validated = _selected_calls(completion, calls)
        message: dict[str, Any] = {"role": "assistant", "content": completion.text or None}
        if validated:
            if not self.capabilities.function_calling:
                raise ProviderTranscriptError("function_calling_unsupported")
            message["tool_calls"] = [_wire_tool_call(call) for call in validated]
        return self._restore_assistant(message)

    # -- applying to outgoing messages ----------------------------------------

    def apply(self, messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Return log-safe copies ready for the captured provider.

        Every incoming thinking field is removed first.  A known assistant
        tool-call batch then gets exactly the supplier fields captured for this
        run.  Unknown or reordered call ids fail closed.
        """
        self._ensure_open()
        prepared: list[dict[str, Any]] = []
        for message in messages:
            if not isinstance(message, Mapping):
                raise ProviderTranscriptError("invalid_message")
            row = _sanitized_message(message)
            role = row.get("role")
            if role == "assistant" and "tool_calls" in row:
                row = self._restore_assistant(row)
            prepared.append(row)
        return prepared

    def _restore_assistant(self, message: dict[str, Any]) -> dict[str, Any]:
        raw = message.get("tool_calls")
        if raw is None:
            return message
        if raw == []:
            message.pop("tool_calls", None)
            return message
        calls = _wire_tool_calls(raw)
        if calls and not self.capabilities.function_calling:
            raise ProviderTranscriptError("function_calling_unsupported")
        identifiers = tuple(call.id for call in calls)
        if not any(_same_calls(batch, calls) for batch in self._batches):
            raise ProviderTranscriptError("foreign_tool_call_id")
        message["tool_calls"] = [_wire_tool_call(call) for call in calls]
        values = self._reply.get(identifiers[0]) if self._context.reply_fields else None
        if values:
            for field in self._context.reply_fields:
                value = values.get(field.wire)
                if value is not None:
                    message[field.wire] = value
        return message

    # -- validation and log-safe metadata -------------------------------------

    def _check_model_identity(self, completion: Completion) -> None:
        version = completion.model_version
        if version is None:
            return
        if (
            not isinstance(version, str)
            or not version
            or (self._context.model_ids and version not in self._context.model_ids)
        ):
            raise ProviderTranscriptError("model_identity_mismatch")

    def log_safe(self) -> dict[str, Any]:
        """Serializable diagnostics containing ids and contract metadata only."""
        rates = self._context.rates
        return {
            "provider": self._context.provider,
            "adapter_type": self._context.adapter_type,
            "profile_id": self._context.profile_id,
            "model": getattr(self._context.snapshot.model, "name", None),
            "model_ids": sorted(self._context.model_ids),
            "capabilities": {
                "function_calling": self._context.capabilities.function_calling,
                "reasoning": self._context.capabilities.reasoning,
            },
            "rates": {
                "input": rates.input,
                "output": rates.output,
                "cached": rates.cached,
                "write": rates.write,
            },
            "tool_call_ids": list(self.tool_call_ids),
            "batches": [list(batch) for batch in self.batches],
            "reply_fields": [
                {"source": field.source, "wire": field.wire} for field in self._context.reply_fields
            ],
            "reasoned_calls": sum(1 for identifier in self._seen if identifier in self._reply),
            "closed": self._closed,
        }

    def __repr__(self) -> str:
        return (
            "ProviderTranscriptState("
            f"provider={self.provider!r}, profile_id={self.profile_id!r}, "
            f"calls={len(self._seen)}, closed={self._closed})"
        )

    __str__ = __repr__
