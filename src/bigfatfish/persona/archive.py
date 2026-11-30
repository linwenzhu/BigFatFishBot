import json
from dataclasses import dataclass

from .memory import MAX_MEMORY, SENSITIVE, clean


@dataclass(frozen=True)
class Advance:
    old: tuple[int, int]
    new: tuple[int, int]
    done: bool


def plan_window(rows, budget, protect):
    """Pick raw offsets before filtering. Count precisely what the model will receive."""
    packets = []
    checked = []
    advances = {}
    for turn, question, answer, q_start, a_start in rows:
        raw = (question, answer)
        old = (q_start, a_start)
        ends = list(old)
        packet = {"turn": turn, "user": "", "character": ""}
        for index, speaker in enumerate(("user", "character")):
            text = raw[index]
            start = old[index]
            if start >= len(text):
                continue
            if not text.strip() or SENSITIVE.search(clean(text)) or protect(text):
                ends[index] = len(text)
                continue
            size = min(MAX_MEMORY, len(text) - start)
            while size:
                packet[speaker] = text[start : start + size]
                if len(json.dumps([*packets, packet], ensure_ascii=False)) <= budget:
                    ends[index] = start + size
                    break
                size //= 2
            if not size:
                packet[speaker] = ""
        new = tuple(ends)
        done = all(end == len(text) for end, text in zip(new, raw, strict=True))
        if new != old or done:
            advances[turn] = Advance(old, new, done)
            checked.append((turn, question, answer))
        if packet["user"] or packet["character"]:
            packets.append(packet)
        if not done:
            break
    return checked, packets, advances
