import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Literal

from .config import Persona

ALIASES = {
    "故乡": ("老家", "打哪来", "哪里人", "出生地", "家乡", "出身", "出生"),
    "职业": ("谋生", "干啥工作", "靠什么吃饭", "本职", "做什么工作", "行当"),
    "外貌": ("长啥样", "看着什么样", "长相", "模样"),
    "服饰": ("穿啥", "穿什么", "衣着", "穿搭", "穿戴", "打扮"),
    "兴趣": ("消磨时间", "打发时间", "有啥爱好", "消遣", "闲暇", "嗜好"),
    "导师": ("师父", "师傅", "带你入门", "谁教你的", "领路人"),
    "住所": ("住哪", "居所", "落脚处", "居住地"),
    "往事": ("以前的事", "经历", "以前发生", "后来怎样", "过去的事"),
}
SECTIONS = {
    "identity",
    "appearance",
    "world",
    "lifestyle",
    "social",
    "story",
    "personality",
    "language",
}
FOLLOWUP = re.compile(r"^(?:那|所以|然后|后来|接着|他|她|这事|那个|上面)")


def tokenize(text: str) -> Counter[str]:
    tokens = Counter(re.findall(r"[a-z0-9]{2,}", text.casefold()))
    for word in re.findall(r"[\u3400-\u9fff]+", text):
        if len(word) == 1:
            tokens[word] += 1
        else:
            tokens.update(word[i : i + 2] for i in range(len(word) - 1))
    return tokens


def chunks(text: str, limit: int = 470):
    segment = ""
    for part in re.split(r"(?<=[。！？；\n])", text):
        if len(segment) + len(part) > limit and segment:
            yield segment.strip()
            segment = ""
        if len(part) > limit:
            for offset in range(0, len(part), limit):
                yield part[offset : offset + limit].strip()
        else:
            segment += part
    if segment.strip():
        yield segment.strip()


@dataclass(frozen=True)
class Passage:
    source: str
    label: str
    text: str


class KnowledgeIndex:
    def __init__(self, persona: Persona) -> None:
        located = {f.field_id: f.ref for f in persona.source.fields} if persona.source else {}
        core = (
            set(persona.source.core_refs + persona.source.voice_refs) if persona.source else set()
        )
        self.aliases = ALIASES | persona.retrieval_aliases
        self.passages = [
            Passage(
                located.get(field, field) + (f"#{number + 1}" if number else ""), fact.label, text
            )
            for section, configured in persona.profile.items()
            if section in SECTIONS
            for key, fact in configured.items()
            for field in [f"{section}.{key}"]
            for number, text in enumerate(chunks(fact.text))
            if text and (number > 0 or field not in core)
        ]
        self.terms = [
            tokenize(self._expand(item.label + " " + item.text, self.aliases))
            for item in self.passages
        ]
        self.lexical = [tokenize(item.label + " " + item.text) for item in self.passages]
        self.frequency = Counter(word for document in self.terms for word in document)
        self.lexical_frequency = Counter(word for document in self.lexical for word in document)
        self.length = sum(sum(document.values()) for document in self.terms) / max(
            1, len(self.terms)
        )
        self.lexical_length = sum(sum(doc.values()) for doc in self.lexical) / max(
            1, len(self.lexical)
        )

    @staticmethod
    def _expand(text: str, aliases) -> str:
        lowered = text.casefold()
        concepts = [
            concept
            for concept, words in aliases.items()
            if concept.casefold() in lowered or any(word.casefold() in lowered for word in words)
        ]
        return text + " " + " ".join(concepts)

    def search(
        self,
        text: str,
        history: list[tuple[int, str, str]] | None = None,
        *,
        mode: Literal["keywords", "bm25", "hybrid"] = "hybrid",
    ) -> list[Passage]:
        queries = Counter()
        indexed, counts, average = self.lexical, self.lexical_frequency, self.lexical_length
        if mode == "hybrid":
            indexed, counts, average = self.terms, self.frequency, self.length
            if history and len(text.strip()) < 24 and FOLLOWUP.search(text.strip()):
                queries.update(tokenize(self._expand(history[-1][1], self.aliases)))
            main = tokenize(self._expand(text, self.aliases))
            queries.update({term: 3 * count for term, count in main.items()})
        else:
            queries.update(tokenize(text))
        ranked = []
        for index, (passage, document) in enumerate(zip(self.passages, indexed, strict=True)):
            matches = queries.keys() & document.keys()
            if not matches:
                continue
            if mode == "keywords":
                score = len(matches)
            else:
                length = sum(document.values()) / max(1, average)
                score = sum(
                    math.log1p((len(indexed) - counts[term] + 0.5) / (counts[term] + 0.5))
                    * ((document[term] * 2.2) / (document[term] + 1.2 * (0.25 + 0.75 * length)))
                    * min(3, queries[term])
                    for term in matches
                )
            if mode == "hybrid":
                label_words = tokenize(self._expand(passage.label, self.aliases))
                score += len(label_words.keys() & queries.keys()) * 0.8
            ranked.append((score, index, passage))
        return [item for _, _, item in sorted(ranked, key=lambda match: (-match[0], match[1]))]
