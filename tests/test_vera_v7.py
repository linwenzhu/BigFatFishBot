import json
import shutil
from pathlib import Path

from bigfatfish.bot import Bot
from bigfatfish.conversation import EngineManager
from bigfatfish.persona.registry import load_persona
from bigfatfish.settings import Settings
from bigfatfish.sillytavern import _bundle
from bigfatfish.store import Store

ROOT = Path(__file__).resolve().parents[1] / "characters/vera"
ROLE = "shen_jianwei"
NAME = f"{ROLE}.json"
V7 = ROOT / "versions/v7" / NAME


class PromptCaptured(Exception):
    pass


async def test_vera_v7_reload_compiles_warmer_prompt_on_both_channels(tmp_path):
    roles = tmp_path / "roles"
    archived = roles / "versions/v6"
    archived.mkdir(parents=True)
    shutil.copyfile(ROOT / "versions/v6" / NAME, archived / NAME)
    shutil.copyfile(archived / NAME, roles / NAME)
    plot = tmp_path / "plot"
    plot.mkdir(mode=0o700)
    vault = plot / NAME
    vault.write_text(
        json.dumps(
            {
                "persona": ROLE,
                "clues": {"synthetic": {"text": "合成线索来自银色纸船"}},
                "secrets": {
                    "hidden": {"fact": "合成剧情答案名为青石长桥", "requires": ["synthetic"]}
                },
            }
        )
    )
    vault.chmod(0o600)
    old_role = load_persona((archived / NAME).read_bytes(), NAME)
    new_role = load_persona(V7.read_bytes(), NAME)
    assert new_role.version == 7 and new_role.profile["identity"]["version"].text == "7"
    ignored = {"version", "voice", "profile", "roleplay"}
    assert new_role.model_dump(exclude=ignored) == old_role.model_dump(exclude=ignored)

    captured = []

    class CaptureEngine:
        async def generate(self, request, budget):
            card, _, _, _ = _bundle(request, structured=True)
            captured.append((request, card))
            raise PromptCaptured

        async def close(self):
            pass

    class NoModel:
        name = "no-network"

        async def complete(self, *args, **kwargs):
            raise AssertionError("VERA configuration verification cannot call a model")

    settings = Settings(
        _env_file=None, persona_dir=roles, plot_dir=plot, experimental_director=True
    )
    engine = EngineManager(
        {ROLE: "sillytavern"}, factories={"sillytavern": lambda *_: CaptureEngine()}
    )
    try:
        async with Store.open(":memory:") as qq, Store.open(":memory:") as wechat:
            bots = [Bot(settings, store, NoModel(), engines=engine) for store in (qq, wechat)]
            bots[1].personas.registry = bots[0].personas.registry
            for bot in bots:
                await bot.store.register("synthetic")
                await bot.store.set_state("synthetic", "allowed")
                await bot.store.consent("synthetic")
                await bot.store.grant_persona("synthetic", ROLE, True)
                await bot.store.select_persona("synthetic", ROLE)
            shutil.copyfile(V7, roles / NAME)
            assert "重新加载" in await bots[0].personas.admin_command("reload")
            for bot, channel in zip(bots, ("qq", "ilink"), strict=True):
                try:
                    await bot.chat("synthetic", "姐姐，夸我一下嘛。", channel=channel)
                except PromptCaptured:
                    pass
            assert len(captured) == 2
            for request, card in captured:
                assert request.version == 7 and request.engine == "sillytavern"
                assert "「我」和「姐姐」自然换着用" in card["personality"]
                assert "她在撒娇" in card["personality"]
                assert "还跟姐姐讲条件啊" in card["mes_example"]
                assert "把玩笑收一收" in card["personality"]
                assert "reply" in card["system_prompt"]

            assert "重新加载" in await bots[0].personas.admin_command(f"rollback {ROLE} 6")
            for bot in bots:
                assert bot.personas.registry.get(ROLE) == old_role
                assert await bot.store.selected_persona("synthetic") == ROLE
                assert ROLE in await bot.store.persona_grants("synthetic")
    finally:
        await engine.close()
