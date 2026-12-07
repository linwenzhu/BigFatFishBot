"""Local indicators for transcript copying. The numbers do not score literature."""

import re
import unicodedata
from dataclasses import dataclass, field

MIN_MATCH = 12
TRANSCRIPT_LINE = re.compile(
    r"^\s*(?:[\[【(]?\d{1,2}:\d{2}(?::\d{2})?[\]】)]?(?:\s|[：:])"
    r"|(?:用户|助手|user|assistant|VERA|沈见微)\s*[：:])",
    re.IGNORECASE,
)


def normalized(text):
    return "".join(
        char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum()
    )


@dataclass
class MatchState:
    length: int = 0
    suffix: int = -1
    edges: dict[str, int] = field(default_factory=dict)


def source_index(chat):
    # Suffix automaton: exact contiguous matching in time proportional to the
    # source and article lengths, even for a long, highly repetitive chat day.
    states = [MatchState()]
    last = 0
    for passage in chat:
        text = normalized(passage)
        if len(text) < MIN_MATCH:
            continue
        for char in text + "\0":
            previous = last
            last = len(states)
            states.append(MatchState(states[previous].length + 1))
            while previous >= 0 and char not in states[previous].edges:
                states[previous].edges[char] = last
                previous = states[previous].suffix
            if previous < 0:
                states[last].suffix = 0
                continue
            target = states[previous].edges[char]
            if states[previous].length + 1 == states[target].length:
                states[last].suffix = target
                continue
            clone = len(states)
            states.append(
                MatchState(
                    states[previous].length + 1,
                    states[target].suffix,
                    states[target].edges.copy(),
                )
            )
            while previous >= 0 and states[previous].edges.get(char) == target:
                states[previous].edges[char] = clone
                previous = states[previous].suffix
            states[last].suffix = states[target].suffix = clone
    return states


@dataclass(frozen=True)
class CopyIndicators:
    verbatim_ratio: float
    longest_match: int
    transcript_line_ratio: float
    transcript_lines: int

    def flags(self):
        results = []
        if self.verbatim_ratio >= 0.45 or self.longest_match >= 48:
            results.append("verbatim_overlap")
        if self.transcript_line_ratio >= 0.4 and self.transcript_lines >= 2:
            results.append("transcript_format")
        return tuple(results)


def copy_indicators(body: str, chat: tuple[str, ...], *, title: str = "") -> CopyIndicators:
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if lines and normalized(lines[0]) == normalized(title):
        lines.pop(0)
    text = normalized("\n".join(lines))
    states = source_index(chat)
    node = length = longest = covered = covered_until = 0
    for end, char in enumerate(text, 1):
        while node and char not in states[node].edges:
            node = states[node].suffix
            length = states[node].length
        target = states[node].edges.get(char)
        if target is None:
            node = length = 0
            continue
        node = target
        length += 1
        if length >= MIN_MATCH:
            longest = max(longest, length)
            covered += end - max(covered_until, end - length)
            covered_until = end
    transcript = sum(bool(TRANSCRIPT_LINE.match(line)) for line in lines)
    return CopyIndicators(
        round(covered / len(text), 4) if text else 0,
        longest,
        round(transcript / len(lines), 4) if lines else 0,
        transcript,
    )
