"""Bounded, process-local runtime observations with no request contents."""

from collections import Counter, deque
from dataclasses import dataclass
from math import ceil
from time import time


@dataclass(frozen=True)
class TurnSample:
    ended_at: float
    elapsed_ms: int
    path: str
    outcome: str
    pi_requested: bool
    pi_started: bool
    pi_outcome: str | None
    fallback: str | None
    provider_calls: int
    http_posts: int
    reserved_micros: int
    known_micros: int


class RuntimeMetrics:
    window_seconds = 3600
    capacity = 512

    def __init__(self):
        self.samples: deque[TurnSample] = deque(maxlen=self.capacity)

    def add(self, turn, elapsed_ms: int, outcome: str) -> None:
        if turn.actual_path is None:
            return
        self.samples.append(
            TurnSample(
                time(),
                elapsed_ms,
                turn.actual_path,
                outcome,
                turn.pi_requested,
                turn.pi_started,
                turn.pi_outcome,
                turn.fallback_reason,
                turn.provider_calls,
                turn.http_posts,
                turn.egress_reserved_micros,
                turn.known_cost_micros,
            )
        )

    def describe(self) -> dict:
        end = time()
        start = end - self.window_seconds
        rows = [item for item in self.samples if start <= item.ended_at <= end]
        times = sorted(item.elapsed_ms for item in rows)

        def percentile(fraction):
            return times[ceil(len(times) * fraction) - 1] if times else None

        return {
            "window_start": start,
            "window_end": end,
            "oldest_sample": rows[0].ended_at if rows else None,
            "sample_count": len(rows),
            "sample_cap": self.capacity,
            "paths": dict(Counter(item.path for item in rows)),
            "outcomes": dict(Counter(item.outcome for item in rows)),
            "pi_attempts": sum(item.pi_requested for item in rows),
            "pi_runs": sum(item.pi_started for item in rows),
            "pi_outcomes": dict(Counter(item.pi_outcome for item in rows if item.pi_outcome)),
            "legacy_fallback_reasons": dict(
                Counter(item.fallback for item in rows if item.fallback)
            ),
            "provider_dispatches_per_turn": dict(Counter(item.provider_calls for item in rows)),
            "http_posts_per_turn": dict(Counter(item.http_posts for item in rows)),
            "response_ms": {"p50": percentile(0.50), "p95": percentile(0.95)},
            "cost_micros_by_currency": {
                "USD": {
                    "reserved_at_dispatch": sum(item.reserved_micros for item in rows),
                    "known": sum(item.known_micros for item in rows),
                }
            },
        }
