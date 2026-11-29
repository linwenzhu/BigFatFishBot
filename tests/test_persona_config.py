import json

import pytest

from bigfatfish.persona.registry import PersonaRegistry, RegistryError


def write(path, **data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_defaults_incomplete_roles_and_test_visibility(tmp_path):
    write(tmp_path / "draft.json", id="draft", name="草稿")
    registry = PersonaRegistry(tmp_path, "旧版助手设定")
    assert [item.id for item in registry.entries()] == ["default", "draft"]
    assert registry.get("default").core == "旧版助手设定"
    assert registry.get("draft").model.max_tokens is None
    assert registry.get("draft").profile == {}
    with_tests = PersonaRegistry(None, "旧版助手设定", include_tests=True)
    assert with_tests.get("test-brief").test_only
    assert with_tests.get("test-story").voice != with_tests.get("test-brief").voice


def test_config_reload_keeps_previous_snapshot_on_malformed_or_unversioned_update(tmp_path):
    config = tmp_path / "role.json"
    write(config, id="role", name="一")
    registry = PersonaRegistry(tmp_path, "")
    old = registry.get("role")
    for data, expected in (
        ({"id": "role", "name": "二"}, "提高版本号"),
        ({"id": "help", "name": "二", "version": 2}, "保留字"),
        ({"id": "role", "model": {"temperature": 3}}, "name"),
    ):
        write(config, **data)
        with pytest.raises(RegistryError, match=expected):
            registry.reload()
        assert registry.get("role") is old
    write(config, id="role", name="二", version=2)
    registry.reload()
    assert registry.get("role").version == 2


def test_duplicate_persona_ids_rejected(tmp_path):
    write(tmp_path / "a.json", id="role", name="一")
    write(tmp_path / "b.json", id="role", name="二")
    with pytest.raises(RegistryError, match="ID 已占用"):
        PersonaRegistry(tmp_path, "")
