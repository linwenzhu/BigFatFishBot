import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic

from pydantic import ValidationError

from ..model import ChatModel, Completion, ModelRates
from .context import Prepared
from .contracts import CREDENTIAL, INTERNAL_MARKERS, Article, Rejected, clean
from .overlap import copy_indicators

VISIBLE_TOKENS = 1_800
PILOT_ATTEMPTS = 2
WORDING = re.compile(r"(?m)^\s*(?:创作分析|素材来源|自我评分|候选作品)\s*[:：]")
CLOSED = {"reserved", "failed"}


def diagnose(body: str, chat: tuple[str, ...] = (), *, title: str = "") -> tuple[str, ...]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    flags = []
    if len(set(paragraphs)) < len(paragraphs):
        flags.append("repeated_paragraph")
    if re.search(r"(?m)^\s*(?:总而言之|综上所述|这让我深刻地认识到)", body):
        flags.append("formulaic_summary")
    return (*flags, *copy_indicators(body, chat, title=title).flags())


def parse_article(raw: str, prepared: Prepared) -> Article:
    if len(raw.encode("utf-8")) > 24_000:
        raise Rejected("response_too_large")
    try:
        article = Article.model_validate_json(raw)
    except ValidationError as exc:
        raise Rejected("invalid_article_json") from exc
    fields = (article.title, article.genre, article.body)
    if any(not text.strip() or clean(text) != text for text in fields):
        raise Rejected("invalid_article_text")
    if any(
        CREDENTIAL.search(text)
        or any(mark in text for mark in (*INTERNAL_MARKERS, *prepared.scope_ids))
        or WORDING.search(text)
        for text in fields
    ):
        raise Rejected("obvious_leak_or_analysis")
    if not set(article.evidence_ids) <= prepared.evidence_ids:
        if not prepared.tolerant_evidence:
            raise Rejected("unknown_evidence_id")
        article = article.model_copy(
            update={
                "evidence_ids": tuple(
                    item for item in article.evidence_ids if item in prepared.evidence_ids
                )
            }
        )
    return article


class Ledger:
    """A local experiment ledger. Reserve before network, fail closed across restarts."""

    def __init__(self, path: Path, cap: int, *, paid: bool):
        self.path, self.cap, self.paid = path, cap, paid
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS experiment(id INT PRIMARY KEY, cap INT, paid INT)"
            )
            db.execute("INSERT OR IGNORE INTO experiment VALUES(1,?,?)", (cap, paid))
            if db.execute("SELECT cap, paid FROM experiment WHERE id=1").fetchone() != (cap, paid):
                raise Rejected("ledger_settings_mismatch")
            db.execute(
                "CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, reserved INT NOT NULL, "
                "actual INT, status TEXT NOT NULL, reason TEXT)"
            )

    def reserve(self, article_id: str, micros: int) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT id,reserved,actual,status FROM attempts").fetchall()
            if any(row[0] == article_id for row in rows):
                raise Rejected("duplicate_article")
            if self.paid and (len(rows) >= PILOT_ATTEMPTS or any(row[3] in CLOSED for row in rows)):
                raise Rejected("paid_experiment_stopped")
            used = sum(reserved if actual is None else actual for _, reserved, actual, _ in rows)
            if micros < 0 or used + micros > self.cap:
                raise Rejected("experiment_budget_exceeded")
            db.execute(
                "INSERT INTO attempts VALUES(?,?,NULL,'reserved',NULL)", (article_id, micros)
            )

    def settle(self, article_id, actual, reason):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "UPDATE attempts SET actual=?,status=?,reason=? WHERE id=? AND status='reserved'",
                (actual, "failed" if reason else "done", reason, article_id),
            )


@dataclass(frozen=True)
class WriterResult:
    article: Article | None = None
    reason: str | None = None
    attempt: int = 0
    ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    reserved_micros: int = 0
    actual_micros: int | None = None
    diagnostics: tuple[str, ...] = ()

    def report(self):
        data = asdict(self)
        if self.article is not None:
            data["article"] = self.article.model_dump(mode="json")
        return data


class FakeModel:
    name = "offline-fixture"

    def __init__(self):
        self.calls = []

    async def complete(self, messages, *, max_tokens, json_mode=False, tools=None):
        self.calls.append((messages, max_tokens, json_mode, tools))
        return Completion(
            '{"title":"合成占位","genre":"随笔","fiction_mode":"mixed",'
            '"body":"这段离线占位文字仅用于验证程序的单次生成流程。"}',
            model_version=self.name,
        )


async def write_once(
    prepared: Prepared,
    model: ChatModel,
    ledger: Ledger,
    *,
    rates: ModelRates | None = None,
    output_bound: int = VISIBLE_TOKENS,
) -> WriterResult:
    if prepared.skip:
        return WriterResult(reason=prepared.skip)
    if ledger.paid and (
        rates is None
        or not rates.input
        or not rates.output
        or rates.cached is None
        or rates.write is None
        or not VISIBLE_TOKENS <= output_bound <= 2_568
    ):
        raise Rejected("paid_rate_or_output_unverified")
    reserved = rates.cost(prepared.input_bound, output_bound) if rates else 0
    ledger.reserve(prepared.article_id, reserved)
    start = monotonic()
    actual = reason = article = None
    input_tokens = output_tokens = None
    try:
        result = await model.complete(
            list(prepared.messages), max_tokens=VISIBLE_TOKENS, json_mode=True
        )
        if result.model_version != model.name:
            raise Rejected("unexpected_model_identity")
        if rates:
            input_tokens, output_tokens = result.prompt_tokens, result.completion_tokens
            if (
                type(input_tokens) is not int
                or type(output_tokens) is not int
                or min(input_tokens, output_tokens) <= 0
            ):
                raise Rejected("missing_usage")
            actual = rates.cost(
                input_tokens,
                output_tokens,
                cached=result.cached_input_tokens,
                write=result.cache_write_tokens,
            )
            if (
                input_tokens > prepared.input_bound
                or output_tokens > output_bound
                or actual > reserved
            ):
                raise Rejected("usage_exceeds_reservation")
        if (
            result.tool_calls
            or result.provider_web_steps
            or (result.finish_reason or "stop") != "stop"
        ):
            raise Rejected("unexpected_completion")
        article = parse_article(result.text, prepared)
    except Rejected as exc:
        reason = str(exc)
    except Exception:
        # SDK failures may carry request content. Persist only a fixed status.
        reason = "generation_failed"
    finally:
        ledger.settle(
            prepared.article_id, actual, reason if article is not None or reason else "interrupted"
        )
    return WriterResult(
        article=article,
        reason=reason,
        attempt=1,
        ms=round((monotonic() - start) * 1_000),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reserved_micros=reserved,
        actual_micros=actual,
        diagnostics=diagnose(article.body, prepared.source_chat, title=article.title)
        if article
        else (),
    )
