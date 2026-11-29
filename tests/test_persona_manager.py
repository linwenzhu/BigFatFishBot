from itertools import count

from test_bot import Harness

from bigfatfish.store import Store


async def test_select_private_restore_restart_and_admin_availability(tmp_path):
    path = tmp_path / "db"
    async with Store.open(path) as store:
        app = Harness(store, persona_test_mode=True)
        assert "test-brief" in await app.send("a", "/personas")
        assert "批准" in await app.send("a", "/persona test-brief")
        a = await app.approve_and_consent("a")
        b = await app.approve_and_consent("b")
        assert "已切换" in await app.send("a", "/persona test-brief")
        assert "测试人格" in await app.send("a", "/persona info")
        assert "默认助手" in await app.send("b", "/persona")
        assert "管理员权限" in await app.send("a", "/persona-admin disable test-brief")
        assert await store.selected_persona(a) == "test-brief"
        assert await store.selected_persona(b) == "default"
        assert "已禁用" in await app.send("owner", "/persona-admin disable test-brief")
        assert "临时使用默认助手" in await app.send("a", "/persona")
    async with Store.open(path) as store:
        app = Harness(store, persona_test_mode=True)
        app.ids = count(100)
        assert "临时使用默认助手" in await app.send("a", "/persona")
        assert "已启用" in await app.send("owner", "/persona-admin enable test-brief")
        assert "test-brief" in await app.send("a", "/persona")
        await app.send("a", "/persona default")
        assert await store.selected_persona(a) == "default"
        assert "已切换" in await app.send("a", "/persona test-story")
        await app.send("a", "/forget")
        assert await store.selected_persona(a) == "default"
