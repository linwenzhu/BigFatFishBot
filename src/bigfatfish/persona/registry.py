from importlib.resources import files
from pathlib import Path

from pydantic import ValidationError

from ..files import atomic_write
from .config import DEFAULT_ID, Persona, validation_messages

MAX_CONFIG_BYTES = 2 * 1024 * 1024


class RegistryError(ValueError):
    pass


def load_persona(raw: bytes, label: str) -> Persona:
    if len(raw) > MAX_CONFIG_BYTES:
        raise RegistryError(f"{label} 配置文件超过 2 MiB")
    try:
        return Persona.model_validate_json(raw)
    except ValidationError as error:
        raise RegistryError(f"{label} · " + "；".join(validation_messages(error))) from None


class PersonaRegistry:
    def __init__(
        self,
        directory: Path | None,
        legacy_prompt: str,
        *,
        include_tests: bool = False,
    ) -> None:
        self.directory = directory
        self.legacy_prompt = legacy_prompt
        self.include_tests = include_tests
        self._entries = self.load()

    def load(self) -> dict[str, Persona]:
        root = files("bigfatfish.persona").joinpath("builtin")
        builtin = ["default.json"]
        if self.include_tests:
            builtin.extend(["test-brief.json", "test-story.json"])
        entries = {}
        for name in builtin:
            persona = load_persona(root.joinpath(name).read_bytes(), name)
            if persona.id == DEFAULT_ID:
                if len(self.legacy_prompt.strip()) > 400:
                    # Long legacy prompts are supported through the default prompt builder budget.
                    persona = persona.model_copy(update={"core": self.legacy_prompt.strip()})
                else:
                    persona = Persona.model_validate(
                        persona.model_dump() | {"core": self.legacy_prompt}
                    )
            entries[persona.id] = persona
        if self.directory is None:
            return entries
        if not self.directory.is_dir() or self.directory.is_symlink():
            raise RegistryError("PERSONA_DIR 必须指向普通配置目录")
        seen = {"default", "test-brief", "test-story"}
        for path in sorted(self.directory.glob("*.json")):
            if not path.is_file() or path.is_symlink():
                raise RegistryError(f"{path.name} 必须是普通配置文件")
            with path.open("rb") as stream:
                persona = load_persona(stream.read(MAX_CONFIG_BYTES + 1), path.name)
            if persona.id in seen:
                raise RegistryError(f"{path.name} 的人格 ID 已占用")
            seen.add(persona.id)
            if not persona.test_only or self.include_tests:
                entries[persona.id] = persona
        return entries

    def get(self, persona_id: str) -> Persona | None:
        return self._entries.get(persona_id)

    def entries(self) -> tuple[Persona, ...]:
        return tuple(self._entries.values())

    def reload(self, validate=None, *, rollback: tuple[str, int] | None = None) -> None:
        candidate = self.load()
        replacement = None
        if rollback:
            selected, version = rollback
            old, staged = self._entries.get(selected), candidate.get(selected)
            if selected == DEFAULT_ID or not old or not staged or version >= old.version:
                raise RegistryError("回滚目标与服务器暂存版本不符")
            if staged.version != version:
                if not self.directory or staged != old:
                    raise RegistryError("请先核对当前角色文件再回滚")
                root = self.directory / "versions"
                archived = root / f"v{version}" / f"{selected}.json"
                active = self.directory / f"{selected}.json"
                if (
                    root.is_symlink()
                    or archived.parent.is_symlink()
                    or archived.is_symlink()
                    or not archived.is_file()
                    or not active.is_file()
                    or active.is_symlink()
                ):
                    raise RegistryError("无法加载已审核版本")
                with active.open("rb") as stream:
                    previous = stream.read(MAX_CONFIG_BYTES + 1)
                with archived.open("rb") as stream:
                    raw = stream.read(MAX_CONFIG_BYTES + 1)
                restored = load_persona(raw, selected)
                if restored.id != selected or restored.version != version:
                    raise RegistryError("版本归档的角色 ID 或版本不匹配")
                candidate[selected] = restored
                backup = root / f"v{old.version}" / f"{selected}.json"
                replacement = active, raw, backup, previous
        for persona_id, persona in candidate.items():
            previous = self._entries.get(persona_id)
            if (
                previous is None
                or persona_id == DEFAULT_ID
                or (rollback and rollback[0] == persona_id)
            ):
                continue
            if persona.version < previous.version or (
                persona.version == previous.version and persona != previous
            ):
                raise RegistryError(f"{persona_id} 的配置变化需要提高版本号")
        if validate:
            for persona in candidate.values():
                validate(persona)
        if replacement:
            active, raw, backup, previous = replacement
            if backup.parent.is_symlink() or backup.is_symlink():
                raise RegistryError("版本备份路径无效")
            backup.parent.mkdir(mode=0o700, exist_ok=True)
            if backup.exists():
                with backup.open("rb") as stream:
                    if stream.read(MAX_CONFIG_BYTES + 1) != previous:
                        raise RegistryError("当前版本与先前归档不一致")
            else:
                atomic_write(backup, previous.decode())
            atomic_write(active, raw.decode())
        self._entries = candidate
