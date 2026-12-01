import httpx
import pytest
from test_unified_core_v2 import QQ, SyntheticModel

from bigfatfish.settings import Settings
from bigfatfish.store import Store
from bigfatfish.unified.api import create_app
from bigfatfish.unified.service import CoreService


async def test_admin_cookie_csrf_confirmation_and_consent_separation(tmp_path):
    key = "adminkey" * 8
    user = "a" * 32
    async with Store.open(tmp_path / "db") as store:
        await store.register(user)
        service = CoreService(Settings(_env_file=None, data_dir=tmp_path), store, SyntheticModel())
        app = create_app(service, {"qq": QQ}, admin_key=key)
        base = "http://127.0.0.1:8810"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=base
        ) as client:
            assert (
                await client.get("/v2/admin/users", headers={"Authorization": f"Bearer {QQ}"})
            ).status_code == 401
            assert (
                await client.post(
                    "/v2/admin/login",
                    json={"credential": key},
                    headers={"Origin": "https://elsewhere.example"},
                )
            ).status_code == 403
            result = await client.post(
                "/v2/admin/login", json={"credential": key}, headers={"Origin": base}
            )
            assert result.status_code == 200
            assert "HttpOnly" in result.headers["set-cookie"]
            assert "SameSite=strict" in result.headers["set-cookie"]
            rows = (await client.get("/v2/admin/users")).json()
            assert len(rows) == 1 and rows[0]["id"] != user
            assert user not in str(rows)
            body = {"action": "allow", "user": rows[0]["id"]}
            assert (
                await client.post("/v2/admin/confirmation", json=body, headers={"Origin": base})
            ).status_code == 403
            headers = {"Origin": base, "X-CSRF-Token": result.json()["csrf"]}
            result = await client.post("/v2/admin/confirmation", json=body, headers=headers)
            operation = body | result.json()
            assert (
                await client.post("/v2/admin/operations", json=operation, headers=headers)
            ).status_code == 200
            assert (
                await client.post("/v2/admin/operations", json=operation, headers=headers)
            ).status_code == 409
            assert await store.user(user) == ("allowed", False)
            assert (await client.get("/v2/admin/usage?days=7")).json()["requests"] == 0
            await store.consent(user)
            for scope in ("global", f"user:{user}"):
                await store._write(
                    "INSERT INTO model_daily VALUES(date('now','+8 hours'),?,1,42,123)", (scope,)
                )
            usage = (await client.get("/v2/admin/usage?days=7")).json()
            assert usage["requests"] == 1 and usage["micros"] == 123
            assert usage["channels"] == [
                {"channel": "unknown", "model_micros": 123, "web_micros": 0}
            ]
            assert len(usage["users"]) == 1 and usage["users"][0]["id"] != user
            assert (await client.get("/v2/admin/overview")).json()["model_latency"]["p95"] is None
            audit = (await client.get("/v2/admin/events")).json()
            assert audit[0]["action"] == "allow" and user not in str(audit)
            assert (await client.get("/v2/admin/tasks")).json() == []
            assert (await client.get("/v2/admin/personas/default/versions")).json() == {
                "current": 1,
                "available": [1],
            }
            assert (
                await client.post("/v2/admin/logout", json={}, headers=headers)
            ).status_code == 200
            assert (await client.get("/v2/admin/users")).status_code == 401
        await service.close()


async def test_admin_rejects_sharing_channel_credential(tmp_path):
    async with Store.open(tmp_path / "db") as store:
        service = CoreService(Settings(_env_file=None, data_dir=tmp_path), store, SyntheticModel())
        token = "z" * 48
        with pytest.raises(ValueError, match="管理凭证"):
            create_app(service, {"qq": token}, admin_key=token)


async def test_admin_cancels_only_unclaimed_task(tmp_path):
    from bigfatfish.unified.journal import Journal

    key = "admincancel" * 5
    origin = "http://127.0.0.1:8810"
    async with Store.open(tmp_path / "db") as store:
        user = "b" * 32
        await store.register(user)
        await store.consent(user)
        journal = Journal(store)
        received = await journal.insert("qq", user, "one", "hash1", "合成保密信息")
        processing = await journal.insert("qq", user, "two", "hash2", "合成保密信息")
        await journal.begin([processing[0]], "default")
        service = CoreService(Settings(_env_file=None, data_dir=tmp_path), store, SyntheticModel())
        app = create_app(service, {"qq": QQ}, admin_key=key)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=origin
        ) as http:
            result = await http.post(
                "/v2/admin/login", json={"credential": key}, headers={"Origin": origin}
            )
            headers = {"Origin": origin, "X-CSRF-Token": result.json()["csrf"]}

            async def cancel(task):
                body = {"action": "cancel", "task": task}
                response = await http.post("/v2/admin/confirmation", json=body, headers=headers)
                return await http.post(
                    "/v2/admin/operations", json=body | response.json(), headers=headers
                )

            assert "合成保密信息" not in (await http.get("/v2/admin/tasks")).text
            assert (await cancel(processing[0])).status_code == 422
            assert (await cancel(received[0])).status_code == 200
            row = await journal.by_id("qq", received[0])
            assert row[6] == "cancelled" and row[4] is None
        await service.close()
