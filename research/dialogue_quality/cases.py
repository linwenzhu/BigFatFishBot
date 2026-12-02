import json
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

DATA = Path(__file__).with_name("datasets")
Role = Literal["default", "vera", "taffy"]


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    role: Role
    scene: str
    history: tuple[tuple[str, str], ...] = ()
    memory: tuple[str, ...] = ()
    user: str
    goal: str


def sections(path: Path) -> Iterator[tuple[str, str, list[str]]]:
    name = spec = ""
    rows: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            if name:
                yield name, spec, rows
            name, spec = line[1:].split("] ", 1)
            rows = []
        elif line:
            rows.append(line)
    if name:
        yield name, spec, rows


def load_cases(name: str) -> list[Case]:
    if name == "formal":
        roles: tuple[Role, ...] = ("vera", "taffy", "default")
        return [
            Case(id=f"d11-f-{scene}-{index}", role=role, scene=scene, user=user, goal=goal)
            for scene, goal, prompts in sections(DATA / "social-cases.txt")
            for index, (role, user) in enumerate(zip(roles, prompts, strict=True), 1)
        ]
    if name not in {"screening", "holdout", "persona"}:
        raise ValueError(f"Unknown dataset: {name}")
    raw = json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
    return [Case.model_validate(row) for row in raw]


def long_cases(*, fixed: bool = False) -> Iterator[tuple[str, list[Case]]]:
    frozen = json.loads((DATA / "long-frozen-assistants.json").read_text(encoding="utf-8"))
    for name, role, turns in sections(DATA / "long-cases.txt"):
        if fixed and name not in frozen:
            continue
        history = list(zip(turns, frozen[name], strict=True)) if fixed else []
        yield (
            name,
            [
                Case(
                    id=f"{name}-{index:02d}",
                    role=role,
                    scene="continuity",
                    user=prompt,
                    history=history[: index - 1],
                    goal="根据已实际送达的轮次，维持角色语气和对话连续性。",
                )
                for index, prompt in enumerate(turns, 1)
            ],
        )
