"""Shared model transport and wallet for the isolated D11 screening run."""

import argparse
import hmac
import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .cases import load_cases, long_cases
from .study_budget import Authorization, Registry

MODEL = "deepseek-flash"
PROVIDER = "https://api.deepseek.com/chat/completions"
MAX_ATTEMPTS = 120
MAX_MICROS = 600_000
MAX_OUTPUT_PER_ATTEMPT = 900
# Reserve at peak no-cache price, rounded in USD micros per dispatched attempt.
INPUT_RATE = 300_000
OUTPUT_RATE = 1_200_000
CACHE_HIT_RATE = 6_000
BODY_LIMIT = 128_000
PREFLIGHT_SENTINEL = "D11 第二轮传输标记。"
ALLOWED_FIELDS = {
    "n",
    "messages",
    "model",
    "temperature",
    "top_p",
    "frequency_penalty",
    "presence_penalty",
    "response_format",
    "stream",
    "stream_options",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "thinking",
    "max_tokens",
}
SCOPES = frozenset(case.id for case in load_cases("screening"))
OFFLINE_SCOPES = (
    SCOPES
    | {case.id for case in load_cases("holdout")}
    | {case.id for _, cases in long_cases() for case in cases}
    | {case.id + "-fixed" for _, cases in long_cases(fixed=True) for case in cases}
)


@dataclass(frozen=True)
class Lane:
    attempts: int
    prompt: int


LANES = {
    "legacy": Lane(2, 12_000),
    "sillytavern": Lane(1, 14_000),
    "maibot": Lane(5, 16_000),
    "spark-hybrid": Lane(1, 12_000),
}
ABLATIONS = {
    "legacy-director-off": (Lane(1, 12_000), frozenset({"d11-s09", "d11-s11"})),
    "legacy-json-only": (Lane(1, 12_000), frozenset({"d11-s09", "d11-s11"})),
    "spark-hybrid-text": (Lane(1, 12_000), frozenset({"d11-s09", "d11-s11"})),
    "sillytavern-full": (Lane(1, 14_000), frozenset({"d11-s02", "d11-s05"})),
    "maibot-no-expressions": (Lane(2, 16_000), frozenset({"d11-s02", "d11-s03"})),
}


def lane_for(engine: str) -> Lane:
    if engine in LANES:
        return LANES[engine]
    return ABLATIONS[engine][0]


MAX_INPUT = len(SCOPES) * sum(row.attempts * row.prompt for row in LANES.values())
MAX_OUTPUT = len(SCOPES) * sum(row.attempts for row in LANES.values()) * MAX_OUTPUT_PER_ATTEMPT


def cost_micros(prompt: int, output: int, cached: int = 0) -> int:
    numerator = (prompt - cached) * INPUT_RATE + cached * CACHE_HIT_RATE + output * OUTPUT_RATE
    return (numerator + 999_999) // 1_000_000


def matrix() -> dict:
    return {
        "model": MODEL,
        "cases": len(SCOPES),
        "planned_final_replies": len(SCOPES) * len(LANES),
        "max_attempts": len(SCOPES) * sum(lane.attempts for lane in LANES.values()),
        "max_input": MAX_INPUT,
        "max_output": MAX_OUTPUT,
        "worst_lane_reservations_micros": len(SCOPES)
        * sum(
            lane.attempts * cost_micros(lane.prompt, MAX_OUTPUT_PER_ATTEMPT)
            for lane in LANES.values()
        ),
        "approved_limit_micros_required": MAX_MICROS,
        "lanes": {name: vars(lane) for name, lane in LANES.items()},
    }


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def normalize(body: dict, engine: str) -> tuple[dict, int]:
    if not isinstance(body, dict) or body.get("model") != MODEL:
        raise HTTPException(400, "Unexpected experiment model")
    if body.keys() - ALLOWED_FIELDS:
        raise HTTPException(400, "Unsupported provider fields")
    if body.pop("n", 1) != 1:
        raise HTTPException(400, "Only one completion per request")
    messages = body.get("messages")
    if not isinstance(messages, list) or not 0 < len(messages) <= 128:
        raise HTTPException(400, "Expected bounded text messages")
    for msg in messages:
        if (
            not isinstance(msg, dict)
            or msg.get("role") not in ("system", "user", "assistant", "tool")
            or msg.keys() - {"role", "content", "name", "tool_calls", "tool_call_id"}
            or not isinstance(msg.get("content"), (str, type(None)))
            or (msg.get("content") is None and msg.get("role") != "assistant")
        ):
            raise HTTPException(400, "Text-only experimental protocol")
    body = {
        **body,
        "thinking": {"type": "disabled"},
        "temperature": 0.48,
        "top_p": 1.0,
        "frequency_penalty": 0,
        "presence_penalty": 0,
    }
    cap = body.get("max_tokens", MAX_OUTPUT_PER_ATTEMPT)
    if type(cap) is not int or not 0 < cap <= MAX_OUTPUT_PER_ATTEMPT:
        raise HTTPException(400, "Output token cap exceeded")
    body["max_tokens"] = cap
    tools = body.get("tools") or []
    if tools:
        if engine not in {"maibot", "maibot-no-expressions"} or not isinstance(tools, list):
            raise HTTPException(400, "Experimental group cannot use tools")
        body["tools"] = [
            tool
            for tool in tools
            if isinstance(tool, dict)
            and tool.get("type") == "function"
            and isinstance(tool.get("function"), dict)
            and tool["function"].get("name") == "reply"
        ]
        if not body["tools"]:
            raise HTTPException(400, "No permitted reply tool")
        body["tool_choice"] = {"type": "function", "function": {"name": "reply"}}
        body["parallel_tool_calls"] = False
    if body.get("stream") is True:
        body["stream_options"] = {"include_usage": True}
    elif body.get("stream", False) is not False:
        raise HTTPException(400, "Invalid stream flag")
    else:
        body.pop("stream_options", None)
    # UTF-8 bound for ordinary text/tool JSON with explicit allowance for serialization framing.
    prompt_bound = len(json_text(body).encode("utf-8")) + 256 + 8 * len(messages)
    if prompt_bound > lane_for(engine).prompt:
        raise HTTPException(413, "Estimated input token cap exceeded")
    return body, prompt_bound


class Ledger:
    def __init__(
        self, path: Path, *, max_micros: int = MAX_MICROS, approval: Authorization | None = None
    ):
        self.approval = approval
        if approval and (path != approval.ledger or max_micros != approval.max_micros):
            raise ValueError("Paid ledger must match the registered approval")
        if not 0 < max_micros <= (approval.plan.peak_micros if approval else MAX_MICROS):
            raise ValueError("Invalid cash ceiling")
        self.path = path
        self.max_micros = max_micros
        if not path.exists():
            if approval:
                raise ValueError("Approved wallet cannot be reset or recreated")
            path.touch(mode=0o600, exist_ok=False)
        if path.stat().st_mode & 0o077 or path.is_symlink():
            raise ValueError("Ledger requires a private regular file")
        with self.connection() as db:
            if approval and db.execute("SELECT identity FROM binding").fetchall() != [
                (approval.identity,)
            ]:
                raise ValueError("Approved wallet identity mismatch")
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
              id INTEGER PRIMARY KEY, engine TEXT NOT NULL, case_id TEXT NOT NULL,
              digest TEXT NOT NULL, status TEXT NOT NULL, input_cap INTEGER NOT NULL,
              output_cap INTEGER NOT NULL, cost_cap INTEGER NOT NULL, request_json TEXT NOT NULL,
              prompt INTEGER, output INTEGER, cached INTEGER, cost INTEGER, elapsed_ms INTEGER,
              reply TEXT, provider_status INTEGER, retry INTEGER NOT NULL
            )""")

    def connection(self):
        return closing(sqlite3.connect(self.path, isolation_level=None))

    def reserve(self, engine: str, case_id: str, body: dict, prompt: int) -> int:
        plan = self.approval.plan if self.approval else None
        if plan and (engine not in plan.engines or case_id not in plan.cases):
            raise HTTPException(404, "Job is outside the approved experiment")
        cap = body["max_tokens"]
        quote = cost_micros(prompt, cap)
        rendered = json_text(body)
        digest = sha256(rendered.encode()).hexdigest()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            used, prompt_sum, output_sum, cash, exceeded = db.execute("""
                SELECT count(*), coalesce(sum(coalesce(prompt,input_cap)),0),
                       coalesce(sum(coalesce(output,output_cap)),0),
                       coalesce(sum(coalesce(cost,cost_cap)),0),
                       coalesce(sum(status='overrun'),0) FROM calls
            """).fetchone()
            attempts, retry = db.execute(
                "SELECT count(*), coalesce(sum(digest=?),0) FROM calls WHERE engine=? AND case_id=?",
                (digest, engine, case_id),
            ).fetchone()
            if (
                exceeded
                or used >= (plan.attempts if plan else MAX_ATTEMPTS)
                or attempts >= lane_for(engine).attempts
                or prompt_sum + prompt > (plan.input_tokens if plan else MAX_INPUT)
                or output_sum + cap > (plan.output_tokens if plan else MAX_OUTPUT)
                or cash + quote > self.max_micros
            ):
                raise HTTPException(429, "Experiment budget exhausted")
            row = db.execute(
                """
                INSERT INTO calls(engine,case_id,digest,status,input_cap,output_cap,cost_cap,
                                  request_json,retry)
                VALUES (?,?,?,'reserved',?,?,?,?,?)
            """,
                (engine, case_id, digest, prompt, cap, quote, rendered, retry),
            )
            db.commit()
            assert row.lastrowid is not None
            return row.lastrowid

    def settle(self, call: int, status: str, http_status: int | None, elapsed: int, reply, usage):
        prompt = output = cached = cost = None
        if isinstance(usage, dict):
            prompt = usage.get("prompt_tokens")
            output = usage.get("completion_tokens")
            if type(prompt) is int and type(output) is int and min(prompt, output) >= 0:
                cached = usage.get("prompt_cache_hit_tokens", 0)
                cached = cached if type(cached) is int and 0 <= cached <= prompt else 0
                cost = cost_micros(prompt, output, cached)
            else:
                prompt = output = None
        with self.connection() as db:
            db.execute(
                """
                UPDATE calls SET status=CASE
                    WHEN ? > input_cap OR ? > output_cap OR ? > cost_cap THEN 'overrun'
                    ELSE ? END, provider_status=?, elapsed_ms=?, reply=?, prompt=?, output=?,
                    cached=?, cost=? WHERE id=? AND status='reserved'
            """,
                (
                    prompt,
                    output,
                    cost,
                    status,
                    http_status,
                    elapsed,
                    json_text(reply),
                    prompt,
                    output,
                    cached,
                    cost,
                    call,
                ),
            )


def remove_reasoning(packet: dict) -> dict:
    for choice in packet.get("choices", []):
        for key in ("message", "delta"):
            if isinstance(choice.get(key), dict):
                choice[key].pop("reasoning_content", None)
    return packet


def application(
    ledger: Ledger,
    client: httpx.AsyncClient,
    *,
    upstream_key: str,
    lab_token: str,
    allow_ablations: bool = False,
) -> FastAPI:
    if len(lab_token) < 32 or not upstream_key:
        raise ValueError("Independent experiment credentials required")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/{engine}/{case_id}/v1/chat/completions")
    async def complete(engine: str, case_id: str, request: Request):
        if not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {lab_token}"):
            raise HTTPException(401, "Unauthorized experiment adapter")
        approved = ledger.approval
        if approved:
            eligible = engine in approved.plan.engines and case_id in approved.plan.cases
        else:
            eligible = (engine in LANES and case_id in OFFLINE_SCOPES) or (
                allow_ablations and engine in ABLATIONS and case_id in ABLATIONS[engine][1]
            )
        if not eligible:
            raise HTTPException(404, "Unknown frozen synthetic case")
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > BODY_LIMIT:
                raise HTTPException(413, "Request body too large")
        try:
            body, prompt = normalize(json.loads(raw), engine)
        except (UnicodeDecodeError, ValueError) as error:
            raise HTTPException(400, "Invalid experimental JSON") from error
        call = ledger.reserve(engine, case_id, body, prompt)
        start = perf_counter()

        def elapsed():
            return round((perf_counter() - start) * 1000)

        upstream = client.build_request(
            "POST",
            PROVIDER,
            headers={"Authorization": f"Bearer {upstream_key}"},
            json=body,
            extensions={"d11_case": (engine, case_id)},
        )
        try:
            response = await client.send(upstream, stream=True)
        except BaseException:
            ledger.settle(call, "transport_error", None, elapsed(), None, None)
            raise
        if not response.is_success:
            await response.aclose()
            ledger.settle(call, "provider_error", response.status_code, elapsed(), None, None)
            return JSONResponse(
                {"error": {"message": "DeepSeek request failed"}}, response.status_code
            )
        if body.get("stream"):
            return StreamingResponse(
                sse(response, ledger, call, elapsed), media_type="text/event-stream"
            )
        try:
            await response.aread()
            packet = remove_reasoning(response.json())
            ledger.settle(
                call,
                "ok",
                response.status_code,
                elapsed(),
                packet.get("choices"),
                packet.get("usage"),
            )
        except BaseException:
            ledger.settle(call, "response_error", response.status_code, elapsed(), None, None)
            raise
        finally:
            await response.aclose()
        return JSONResponse(packet)

    return app


async def sse(response, ledger: Ledger, call: int, elapsed):
    usage = None
    output = []
    status = "incomplete_stream"
    try:
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                status = "ok"
                yield "data: [DONE]\n\n"
                break
            packet = remove_reasoning(json.loads(data))
            usage = packet.get("usage") or usage
            output.extend(choice.get("delta", {}) for choice in packet.get("choices", []))
            yield f"data: {json_text(packet)}\n\n"
    finally:
        ledger.settle(call, status, response.status_code, elapsed(), output, usage)
        await response.aclose()


def preflight_provider(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    message = {"role": "assistant", "content": PREFLIGHT_SENTINEL}
    finish = "stop"
    if body.get("tools"):
        message["content"] = None
        message["tool_calls"] = [
            {
                "id": "d11-transport-tool",
                "type": "function",
                "index": 0,
                "function": {"name": "reply", "arguments": '{"chat_anlyze":"合成连通探针"}'},
            }
        ]
        finish = "tool_calls"
    elif body.get("response_format"):
        message["content"] = json_text({"reply": PREFLIGHT_SENTINEL})
    usage = {"prompt_tokens": 25, "completion_tokens": 10, "total_tokens": 35}
    packet = {"id": "d11-preflight", "created": 0, "model": MODEL}
    if not body.get("stream"):
        return httpx.Response(
            200,
            json=packet
            | {
                "object": "chat.completion",
                "usage": usage,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            },
        )
    packet["object"] = "chat.completion.chunk"
    frames = [
        packet | {"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
        packet | {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
        packet | {"choices": [], "usage": usage},
    ]
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text="".join(f"data: {json_text(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n",
    )


NATIVE_MESSAGE = re.compile(r'^<message msg_id="([^"]+)"[^>]*>\n(.*)$', re.DOTALL)


def normalized_request(body: dict) -> tuple[str, dict[str, str]]:
    """Keep all fields except native message aliases in their recognized header position."""
    # JSON round-trip avoids mutating the original journal row or its nested children.
    snapshot = json.loads(json_text(body))
    aliases = {}
    for index, msg in enumerate(snapshot["messages"]):
        match = NATIVE_MESSAGE.fullmatch(msg.get("content") or "")
        if match:
            old = match.group(1)
            if old in aliases:
                raise ValueError("Ambiguous native message alias")
            marker = f"d11-message-{index}"
            aliases[old] = marker
            msg["content"] = (
                msg["content"][: match.start(1)] + marker + msg["content"][match.end(1) :]
            )
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(canonical.encode()).hexdigest(), aliases


def replay_tool_targets(original: dict, current: dict, result: list[dict]) -> list[dict]:
    _, old = normalized_request(original)
    _, new = normalized_request(current)
    by_marker = {alias: identifier for identifier, alias in new.items()}
    replacements = {
        identifier: by_marker[alias] for identifier, alias in old.items() if alias in by_marker
    }

    streamed = [tool for delta in result for tool in delta.get("tool_calls", [])]
    if not streamed:
        return result
    if any(tool.get("index") != 0 for tool in streamed):
        raise ValueError("Only the single approved native reply tool can be replayed")
    first = streamed[0]
    if first.get("function", {}).get("name") != "reply":
        raise ValueError("Unexpected native action in replay")
    args = json.loads("".join(tool["function"].get("arguments", "") for tool in streamed))
    target = args.get("msg_id")
    if target in replacements:
        args["msg_id"] = replacements[target]
    delta = {"tool_calls": [first | {"function": {"name": "reply", "arguments": json_text(args)}}]}
    return [{"role": "assistant"}, delta]


def replay_model_rows(path: Path):
    """Serve only already-paid synthetic replies, for native delivery replays."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("""
            SELECT engine,case_id,request_json,reply,prompt,output,cached FROM calls
            WHERE engine IN ('maibot', 'maibot-no-expressions') AND status='ok' ORDER BY id
        """).fetchall()
    jobs = {}
    for engine, case_id, wire, reply, prompt, output, cached in rows:
        jobs.setdefault((engine, case_id), []).append(
            (json.loads(wire), json.loads(reply), prompt, output, cached)
        )

    def respond(request: httpx.Request) -> httpx.Response:
        job = request.extensions["d11_case"]
        candidates = jobs.get(job, [])
        if not candidates:
            return httpx.Response(409)
        original, result, prompt, output, cached = candidates[0]
        body = json.loads(request.content)
        try:
            if normalized_request(body)[0] != normalized_request(original)[0]:
                return httpx.Response(409, json={"error": "replay_fingerprint_mismatch"})
        except (KeyError, ValueError, TypeError):
            return httpx.Response(409, json={"error": "invalid_replay_request"})
        candidates.pop(0)
        packet = {"id": "d11-paid-delivery-replay", "created": 0, "model": MODEL}
        usage = {
            "prompt_tokens": prompt,
            "completion_tokens": output,
            "total_tokens": prompt + output,
            "prompt_cache_hit_tokens": cached,
        }
        if not body.get("stream"):
            return httpx.Response(
                200,
                json=packet
                | {
                    "object": "chat.completion",
                    "usage": usage,
                    "choices": result,
                },
            )
        result = replay_tool_targets(original, body, result)
        packet["object"] = "chat.completion.chunk"
        frames = [
            packet | {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            for delta in result
        ]
        finish = "tool_calls" if any(delta.get("tool_calls") for delta in result) else "stop"
        frames.extend(
            [
                packet | {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                packet | {"choices": [], "usage": usage},
            ]
        )
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            text="".join(f"data: {json_text(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n",
        )

    return respond


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matrix", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--approved-live", action="store_true")
    modes.add_argument("--offline-preflight", action="store_true")
    modes.add_argument("--delivery-replay", type=Path)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--study-id")
    parser.add_argument("--approved-ablations", action="store_true")
    parser.add_argument("--port", type=int, default=18744)
    args = parser.parse_args()
    if args.matrix:
        print(json_text(matrix()))
        return
    approval = None
    if args.approved_live:
        if not args.study_id or args.ledger or args.approved_ablations:
            parser.error("Paid dispatch requires a registered study ID and its existing wallet")
        approval = Registry().open(args.study_id)
        args.ledger = approval.ledger
    elif not args.ledger or not (args.offline_preflight or args.delivery_replay):
        parser.error("Offline mode requires a separate ledger")
    key = (
        "offline-preflight"
        if args.offline_preflight or args.delivery_replay
        else os.environ.get("BFF_D11_EXPERIMENT_API_KEY", "")
    )
    token = os.environ.get("BFF_D11_LAB_TOKEN", "")
    transport = None
    if args.offline_preflight:
        transport = httpx.MockTransport(preflight_provider)
    elif args.delivery_replay:
        if args.ledger.resolve() == args.delivery_replay.resolve():
            parser.error("Replay log requires a separate offline ledger")
        transport = httpx.MockTransport(replay_model_rows(args.delivery_replay))
    client = httpx.AsyncClient(
        trust_env=False,
        timeout=httpx.Timeout(60, connect=10),
        transport=transport,
    )

    @asynccontextmanager
    async def lifespan(_app):
        async with client:
            yield

    app = application(
        Ledger(
            args.ledger,
            max_micros=approval.max_micros if approval else MAX_MICROS,
            approval=approval,
        ),
        client,
        upstream_key=key,
        lab_token=token,
        allow_ablations=args.approved_ablations,
    )
    app.router.lifespan_context = lifespan
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
