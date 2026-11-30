"""Shared read-only tools with explicit schemas and bounded per-turn execution."""

import ast
import asyncio
import json
import logging
import math
import operator
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..budget import BudgetExceeded
from ..model import ModelUnavailable

log = logging.getLogger(__name__)


class Args(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, hide_input_in_errors=True
    )


class Query(Args):
    query: str = Field(min_length=1, max_length=128)


class SearchArgs(Query):
    count: int = Field(5, ge=1, le=5)
    after: date | None = None
    before: date | None = None
    site: str | None = Field(None, max_length=75, pattern=r"^[a-z0-9.-]+$")
    language: Literal["zh", "en"] | None = None


class URLArgs(Args):
    url: str = Field(min_length=8, max_length=400)


class CalcArgs(Args):
    expression: str = Field(min_length=1, max_length=180)


class DateArgs(Args):
    action: Literal["now", "convert", "difference"] = "now"
    value: str = Field("", max_length=60)
    end: str = Field("", max_length=60)
    target: str = Field("", max_length=64)


class Source(Args):
    title: Annotated[str, Field(max_length=150)]
    url: Annotated[str, Field(max_length=400)]
    tool: Literal["web_search", "read_url"]
    fetched_at: int
    published_at: str | None = Field(None, max_length=40)


@dataclass(frozen=True)
class Result:
    content: str = ""
    sources: tuple[Source, ...] = ()
    error: str | None = None
    elapsed_ms: int = 0
    truncated: bool = False
    structure: dict | None = None
    retrieved_at: int = field(default_factory=lambda: int(time.time()))

    def packet(self) -> dict:
        return {
            "ok": self.error is None,
            "error": self.error,
            "content": self.content,
            "sources": [source.model_dump() for source in self.sources],
            "retrieved_at": self.retrieved_at,
            "elapsed_ms": self.elapsed_ms,
            "truncated": self.truncated,
            "data": self.structure,
            "retryable": self.error in {"timeout", "turn_timeout", "upstream", "http_status"},
        }


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[Args]
    run: Callable[[Args], Awaitable[Result]]
    category: str
    timeout: float = 7
    risk: Literal["low", "high"] = "low"
    side_effect: bool = False
    available: bool = True

    def specification(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.arguments.model_json_schema(),
            },
        }


class Registry:
    def __init__(self, *tools: Tool):
        self.tools: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: Tool):
        if tool.name in self.tools:
            raise ValueError("duplicate tool")
        self.tools[tool.name] = tool


@dataclass
class Context:
    user: str
    persona: str
    request_id: str
    allowed: frozenset[str]
    timezone: str
    remaining: int
    seen: set = field(default_factory=set)


class Executor:
    def __init__(self, size: int = 4):
        self.slots = asyncio.Semaphore(size)

    async def call(self, registry: Registry, context: Context, name: str, raw: str) -> Result:
        start = time.perf_counter()
        tool = registry.tools.get(name)
        result = await self._call(context, tool, raw)
        elapsed = round((time.perf_counter() - start) * 1000)
        structure = result.structure
        if structure and len(json.dumps(structure, ensure_ascii=False).encode()) > 1400:
            structure = None
        log.info(
            "agent_tool",
            extra={
                "tool": tool.name if tool else "unknown",
                "elapsed_ms": elapsed,
                "tool_error": result.error,
                "source_count": len(result.sources),
                "tool_request": context.request_id,
            },
        )
        return Result(
            result.content[:2200],
            result.sources[:5],
            result.error,
            elapsed,
            result.truncated or len(result.content) > 2200 or structure != result.structure,
            structure,
            result.retrieved_at,
        )

    async def _call(self, context: Context, tool: Tool | None, raw: str) -> Result:
        if context.remaining <= 0:
            return Result(error="tool_budget")
        context.remaining -= 1
        if not tool:
            return Result(error="unknown_tool")
        if (
            tool.name not in context.allowed
            or not tool.available
            or tool.side_effect
            or tool.risk != "low"
        ):
            return Result(error="denied")
        try:
            if len(raw) > 1600:
                return Result(error="invalid_arguments")
            args = tool.arguments.model_validate_json(raw)
            key = (tool.name, json.dumps(args.model_dump(mode="json"), sort_keys=True))
            if key in context.seen:
                return Result(error="duplicate")
            context.seen.add(key)
            async with asyncio.timeout(tool.timeout), self.slots:
                return await tool.run(args)
        except TimeoutError:
            return Result(error="timeout")
        except ValidationError:
            return Result(error="invalid_arguments")
        except BudgetExceeded:
            return Result(error="model_budget")
        except ModelUnavailable:
            return Result(error="upstream")
        except Exception:
            return Result(error="tool_failed")


BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
}
FUNCTIONS = {
    key: getattr(math, key)
    for key in ("sqrt", "sin", "cos", "tan", "log", "log10", "exp", "floor", "ceil")
}
FUNCTIONS["abs"] = abs


def evaluate(raw: str) -> float:
    import re

    # Python's percent operator is deliberately excluded; literal percentages expand to division.
    expr = re.sub(
        r"(\d+(?:\.\d+)?)\s*%",
        r"(\1/100)",
        raw.replace("×", "*").replace("÷", "/").replace("^", "**"),
    )
    if len(expr) > 450:
        raise ValueError
    tree = ast.parse(expr.strip(), mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 64:
        raise ValueError

    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            n = node.value
        elif isinstance(node, ast.Name) and node.id in {"pi", "e"}:
            n = getattr(math, node.id)
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            n = visit(node.operand) * (-1 if isinstance(node.op, ast.USub) else 1)
        elif isinstance(node, ast.BinOp) and type(node.op) in BINARY:
            a, b = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Pow) and abs(b) > 100:
                raise ValueError
            n = BINARY[type(node.op)](float(a), float(b))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in FUNCTIONS
            and len(node.args) == 1
            and not node.keywords
        ):
            n = FUNCTIONS[node.func.id](visit(node.args[0]))
        else:
            raise ValueError
        if type(n) not in (int, float) or abs(n) > 1e100 or not math.isfinite(n):
            raise ValueError
        return n

    return float(visit(tree.body))


async def calculate(args: CalcArgs) -> Result:
    try:
        value = format(evaluate(args.expression), ".14g")
        return Result(value, structure={"value": value})
    except (ValueError, SyntaxError, ArithmeticError):
        return Result(error="invalid_expression")


def clock_result(args: DateArgs, timezone: str) -> Result:
    try:
        zone = ZoneInfo(timezone)
        if args.action == "difference":
            days = (date.fromisoformat(args.end) - date.fromisoformat(args.value)).days
            return Result(f"现实日期间隔 {days} 天", structure={"days": days})
        if args.action == "convert":
            value = datetime.fromisoformat(args.value)
            if not args.target:
                raise ValueError
            if value.tzinfo is None:
                value = value.replace(tzinfo=zone)
            value = value.astimezone(ZoneInfo(args.target))
        else:
            value = datetime.now(zone)
        weekday = "一二三四五六日"[value.weekday()]
        return Result(
            f"现实时间 {value.isoformat(timespec='seconds')}，星期{weekday}",
            structure={"datetime": value.isoformat(timespec="seconds"), "weekday": weekday},
        )
    except (ValueError, KeyError, OverflowError):
        return Result(error="invalid_datetime")
