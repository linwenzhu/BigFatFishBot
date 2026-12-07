import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from test_d13_unified_fastapi import KEY, TOKENS, client, setup_core
from test_unified_core_v2 import SyntheticModel, provision

from bigfatfish.store import Store
from bigfatfish.unified import admin_auth
from bigfatfish.unified.admin import COOKIE
from bigfatfish.unified.admin_auth import (
    AdminCredentials,
    AdminSessions,
    load_credentials,
    sessions_path,
    set_password,
    write_credentials,
)
from bigfatfish.unified.api import create_app

PASSWORD = secrets.token_urlsafe(18)


def credentials_file(tmp_path: Path) -> Path:
    path = tmp_path / "admin-auth.json"
    write_credentials(path, AdminCredentials.create("admin", PASSWORD))
    return path


@asynccontextmanager
async def app_for(tmp_path: Path, auth_file: Path, *, legacy_enabled=True):
    settings = provision(tmp_path).model_copy(update={"admin_legacy_key_enabled": legacy_enabled})
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        yield create_app(
            directory,
            TOKENS,
            admin_key=KEY,
            admin_auth=auth_file,
        )


async def test_password_login_remember_and_logout(tmp_path):
    auth_file = credentials_file(tmp_path)
    async with app_for(tmp_path, auth_file) as app, client(app) as http:
        bad = await http.post(
            "/v2/admin/login",
            headers={"Origin": "http://127.0.0.1:8810"},
            json={"username": "admin", "password": "wrong-password", "remember": False},
        )
        assert bad.status_code == 401

        response = await http.post(
            "/v2/admin/login",
            headers={"Origin": "http://127.0.0.1:8810"},
            json={"username": "admin", "password": PASSWORD, "remember": True},
        )
        assert response.status_code == 200
        assert "Max-Age=2592000" in response.headers["set-cookie"]
        csrf = response.json()["csrf"]
        session = await http.get("/v2/admin/session")
        assert session.status_code == 200 and session.json()["csrf"] == csrf
        assert (await http.get("/v2/admin/overview")).status_code == 200
        confirmation = await http.post(
            "/v2/admin/confirmation",
            headers={"Origin": "http://127.0.0.1:8810", "X-CSRF-Token": csrf},
            json={"action": "cancel"},
        )
        assert confirmation.status_code == 200

        token = http.cookies.get(COOKIE)
        assert token
        stored = (tmp_path / "admin-sessions.json").read_text()
        assert token not in stored and "csrf" in stored

        logout = await http.post(
            "/v2/admin/logout", headers={"Origin": "http://127.0.0.1:8810", "X-CSRF-Token": csrf}
        )
        assert logout.status_code == 200
        assert (await http.get("/v2/admin/session")).status_code == 401


async def test_default_cookie_is_browser_session_and_password_not_on_disk(tmp_path):
    auth_file = credentials_file(tmp_path)
    raw = auth_file.read_text()
    assert PASSWORD not in raw and "password" not in raw.lower()
    async with app_for(tmp_path, auth_file) as app, client(app) as http:
        response = await http.post(
            "/v2/admin/login",
            headers={"Origin": "http://127.0.0.1:8810"},
            json={"username": "admin", "password": PASSWORD},
        )
        assert response.status_code == 200
        cookie = response.headers["set-cookie"]
        assert "Max-Age" not in cookie


async def test_admin_sessions_survive_new_store_instance(tmp_path):
    auth_file = credentials_file(tmp_path)
    path = sessions_path(auth_file)
    first = AdminSessions(path)
    first.add(
        "cookie-token",
        "csrf-token",
        seconds=3600,
        epoch=1,
        username="admin",
        remember=True,
    )
    second = AdminSessions(path)
    assert second.get("cookie-token", epoch=1) == "csrf-token"
    assert second.get("cookie-token", epoch=2) is None


async def test_legacy_key_login_remains_compatible(tmp_path):
    auth_file = credentials_file(tmp_path)
    async with app_for(tmp_path, auth_file) as app, client(app) as http:
        response = await http.post(
            "/v2/admin/login",
            headers={"Origin": "http://127.0.0.1:8810"},
            json={"credential": KEY},
        )
        assert response.status_code == 200
        assert (await http.get("/v2/admin/session")).status_code == 200


async def test_login_failures_are_rate_limited(tmp_path):
    auth_file = credentials_file(tmp_path)
    async with app_for(tmp_path, auth_file) as app, client(app) as http:
        for _ in range(6):
            response = await http.post(
                "/v2/admin/login",
                headers={"Origin": "http://127.0.0.1:8810"},
                json={"username": "admin", "password": "wrong-password"},
            )
            assert response.status_code == 401
        blocked = await http.post(
            "/v2/admin/login",
            headers={"Origin": "http://127.0.0.1:8810"},
            json={"username": "admin", "password": PASSWORD},
        )
        assert blocked.status_code == 429


async def test_remembered_session_survives_new_app(tmp_path):
    auth_file = credentials_file(tmp_path)
    (tmp_path / "first").mkdir()
    async with app_for(tmp_path / "first", auth_file) as app, client(app) as http:
        response = await http.post(
            "/v2/admin/login",
            headers={"Origin": "http://127.0.0.1:8810"},
            json={"username": "admin", "password": PASSWORD, "remember": True},
        )
        assert response.status_code == 200
        token = http.cookies.get(COOKIE)
        assert token

    (tmp_path / "second").mkdir()
    async with app_for(tmp_path / "second", auth_file) as app, client(app) as http:
        http.headers["Cookie"] = f"{COOKIE}={token}"
        session = await http.get("/v2/admin/session")
        assert session.status_code == 200
        assert session.json()["csrf"]


async def test_expired_session_is_rejected(tmp_path):
    auth_file = credentials_file(tmp_path)
    sessions = AdminSessions(sessions_path(auth_file))
    sessions.add(
        "expired-token",
        "csrf-token",
        seconds=0,
        epoch=1,
        username="admin",
        remember=True,
    )
    assert sessions.get("expired-token", epoch=1) is None


def test_set_password_writes_only_hash(tmp_path, monkeypatch):
    path = tmp_path / "admin-auth.json"
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    monkeypatch.setattr(admin_auth.getpass, "getpass", lambda _prompt: PASSWORD)
    assert set_password(path) == "admin"
    assert path.stat().st_mode & 0o777 == 0o600
    assert PASSWORD not in path.read_text()
    credentials = load_credentials(path)
    assert credentials is not None
    assert credentials.verify(PASSWORD)
    assert not credentials.verify("wrong-password")


async def test_password_login_without_legacy_key(tmp_path):
    auth_file = credentials_file(tmp_path)
    settings = provision(tmp_path)
    async with Store.open(tmp_path / "qq.sqlite3") as qq, Store.open(tmp_path / "wx.sqlite3") as wx:
        directory = await setup_core(settings, qq, wx, SyntheticModel())
        app = create_app(directory, TOKENS, admin_auth=auth_file)
        async with client(app) as http:
            response = await http.post(
                "/v2/admin/login",
                headers={"Origin": "http://127.0.0.1:8810"},
                json={"username": "admin", "password": PASSWORD},
            )
            assert response.status_code == 200
            assert (await http.get("/v2/admin/session")).status_code == 200


async def test_runtime_status_and_switch_validation(tmp_path):
    auth_file = credentials_file(tmp_path)
    async with app_for(tmp_path, auth_file) as app, client(app) as http:
        login = await http.post(
            "/v2/admin/login",
            headers={"Origin": "http://127.0.0.1:8810"},
            json={"username": "admin", "password": PASSWORD},
        )
        assert login.status_code == 200
        csrf = login.json()["csrf"]
        headers = {"Origin": "http://127.0.0.1:8810", "X-CSRF-Token": csrf}
        runtime = await http.get("/v2/admin/runtime")
        assert runtime.status_code == 200
        assert runtime.json()["active"] == "legacy"
        body = {"action": "runtime_switch", "runtime": "legacy"}
        nonce = await http.post("/v2/admin/confirmation", headers=headers, json=body)
        assert nonce.status_code == 200
        switched = await http.post(
            "/v2/admin/operations", headers=headers, json=body | nonce.json()
        )
        assert switched.status_code == 200
        assert switched.json()["active"] == "legacy"
        body = {"action": "runtime_switch", "runtime": "pi"}
        nonce = await http.post("/v2/admin/confirmation", headers=headers, json=body)
        assert nonce.status_code == 200
        rejected = await http.post(
            "/v2/admin/operations", headers=headers, json=body | nonce.json()
        )
        assert rejected.status_code == 409


async def test_live_rotation_revokes_existing_password_and_legacy_sessions(tmp_path):
    path = credentials_file(tmp_path)
    origin = {"Origin": "http://127.0.0.1:8810"}
    new = secrets.token_urlsafe(18)
    async with app_for(tmp_path, path) as app, client(app) as http, client(app) as legacy:
        assert (
            await http.post(
                "/v2/admin/login", headers=origin, json={"username": "admin", "password": PASSWORD}
            )
        ).is_success
        assert (
            await legacy.post("/v2/admin/login", headers=origin, json={"credential": KEY})
        ).is_success
        write_credentials(path, AdminCredentials.create("admin", new, epoch=2))
        assert (await http.get("/v2/admin/session")).status_code == 401
        assert (await legacy.get("/v2/admin/session")).status_code == 401
        assert (
            await http.post(
                "/v2/admin/login", headers=origin, json={"username": "admin", "password": PASSWORD}
            )
        ).status_code == 401
        assert (
            await http.post(
                "/v2/admin/login", headers=origin, json={"username": "admin", "password": new}
            )
        ).is_success
        path.write_text("[]")
        assert (await http.get("/v2/admin/session")).status_code == 503
        assert (
            await legacy.post("/v2/admin/login", headers=origin, json={"credential": KEY})
        ).status_code == 503


async def test_legacy_key_can_be_disabled_and_rejection_is_audited(tmp_path):
    path = credentials_file(tmp_path)
    origin = {"Origin": "http://127.0.0.1:8810"}
    async with app_for(tmp_path, path, legacy_enabled=False) as app, client(app) as http:
        assert (
            await http.post("/v2/admin/login", headers=origin, json={"credential": KEY})
        ).status_code == 401
        async with Store.open(tmp_path / "qq.sqlite3") as store:
            assert await store._rows("SELECT action,target,ok FROM admin_audit") == [
                ("legacy_key_login", "local_admin", 0)
            ]
        assert (
            await http.post(
                "/v2/admin/login", headers=origin, json={"username": "admin", "password": PASSWORD}
            )
        ).is_success
