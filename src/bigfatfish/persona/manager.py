import asyncio
import re

from ..store import Store
from .config import DEFAULT_ID, Persona
from .registry import PersonaRegistry, RegistryError

PERSONA_HELP = (
    "/personas 查看可用人格\n"
    "/persona 查看当前人格\n"
    "/persona <人格ID> 切换人格\n"
    "/persona default 恢复默认助手\n"
    "/persona info 查看当前人格公开设定"
)


class PersonaManager:
    def __init__(self, registry: PersonaRegistry, store: Store, validate=None) -> None:
        self.registry = registry
        self.store = store
        self.validate = validate
        self.lock = asyncio.Lock()

    def available(self, persona: Persona, overrides: dict[str, bool]) -> bool:
        return persona.id == DEFAULT_ID or overrides.get(persona.id, persona.enabled)

    async def permitted(self, user: str, role: Persona) -> bool:
        return self.available(role, await self.store.persona_availability()) and (
            role.visibility == "public" or role.id in await self.store.persona_grants(user)
        )

    async def list(self, user: str = "") -> str:
        async with self.lock:
            overrides = await self.store.persona_availability()
            grants = await self.store.persona_grants(user)
            return "\n".join(
                f"{role.id} · {role.name}"
                for role in self.registry.entries()
                if self.available(role, overrides)
                and (role.visibility == "public" or role.id in grants)
            )

    async def resolve(self, user: str) -> tuple[Persona, bool]:
        async with self.lock:
            selected = await self.store.selected_persona(user)
            persona = self.registry.get(selected)
            if (
                persona
                and self.available(persona, await self.store.persona_availability())
                and await self.permitted(user, persona)
            ):
                return persona, False
            default = self.registry.get(DEFAULT_ID)
            assert default is not None
            return default, True

    async def select(self, user: str, persona_id: str) -> str:
        async with self.lock:
            role = self.registry.get(persona_id)
            if (
                role is None
                or not self.available(role, await self.store.persona_availability())
                or not await self.permitted(user, role)
            ):
                return "该人格当前不可用。输入 /personas 查看。"
            await self.store.select_persona(user, role.id)
            return f"已切换人格 {role.name}（{role.id}）。"

    async def user_command(self, user: str, arg: str) -> str:
        if arg == "help":
            return PERSONA_HELP
        if arg in {"", "info"}:
            role, fallback = await self.resolve(user)
            text = f"当前人格 {role.name}（{role.id}）"
            if fallback:
                text += "\n上次选择的人格当前不可用，已临时使用默认助手。"
            if arg == "info":
                text += f"\n配置版本 {role.version}"
                if role.description:
                    text += f"\n{role.description}"
                if role.test_only:
                    text += "\n这是临时测试人格。"
            return text
        return await self.select(user, arg)

    async def admin_command(self, arg: str) -> str:
        fields = arg.split()
        if not fields or fields == ["help"]:
            return (
                "/persona-admin list 查看全局状态\n"
                "/persona-admin enable <人格ID> 启用\n"
                "/persona-admin disable <人格ID> 禁用\n"
                "/persona-admin reload|import 校验并加载服务端暂存配置\n"
                "/persona-admin grant|revoke <人格ID> <申请编号> 管理访问\n"
                "/persona-admin rollback <人格ID> <目标版本> 加载服务端暂存旧版"
            )
        async with self.lock:
            rollback = fields[0] == "rollback" and len(fields) == 3
            if fields in (["reload"], ["import"]) or rollback:
                try:
                    target = (fields[1], int(fields[2])) if rollback else None
                    await asyncio.to_thread(self.registry.reload, self.validate, rollback=target)
                except (ValueError, OSError) as error:
                    details = (
                        str(error) if isinstance(error, RegistryError) else type(error).__name__
                    )
                    return f"人格配置重载失败，继续使用原配置。\n{details}"
                return "人格配置已重新加载。"
            if fields == ["list"]:
                overrides = await self.store.persona_availability()
                return "\n".join(
                    f"{role.id} · v{role.version} · {role.visibility} · {'启用' if self.available(role, overrides) else '禁用'}"
                    for role in self.registry.entries()
                )
            if len(fields) == 3 and fields[0] in {"grant", "revoke"}:
                action, role_id, actor = fields
                role = self.registry.get(role_id)
                if (
                    not role
                    or role.visibility != "private"
                    or not re.fullmatch(r"[0-9a-f]{32}", actor)
                ):
                    return "请使用私有人格 ID 及已注册用户的 32 位申请编号。"
                changed = await self.store.grant_persona(actor, role_id, action == "grant")
                return "权限已更新。" if changed else "查无此编号。"
            if len(fields) != 2 or fields[0] not in {"enable", "disable"}:
                return "用法 /persona-admin help"
            command, persona_id = fields
            if self.registry.get(persona_id) is None:
                return "人格 ID 不存在。"
            if persona_id == DEFAULT_ID:
                return "默认助手始终启用。"
            await self.store.set_persona_availability(persona_id, command == "enable")
            return f"{persona_id} 已{'启用' if command == 'enable' else '禁用'}。"
