import asyncio

import pytest
from test_unified_core_v2 import BOT, FRIEND, QQ, SyntheticModel, actor, client, envelope

from bigfatfish.settings import Settings
from bigfatfish.store import Store
from bigfatfish.unified.service import CoreService, Inbound


async def until(function, condition):
    for _ in range(200):
        value = await function()
        if condition(value):
            return value
        await asyncio.sleep(0.005)
    pytest.fail("task did not settle")


async def claim(http, url):
    response = await until(lambda: http.post(url + "/reply"), lambda r: r.status_code == 200)
    return response.json()


async def submit(http, body):
    response = await http.post("/v2/messages", json=body)
    assert response.status_code == 202
    return "/v2/tasks/" + response.json()["id"]


async def accept(http, url, part, outcome="accepted"):
    response = await http.post(url + "/receipt", json={"reply_id": part["id"], "outcome": outcome})
    assert response.status_code == 204


async def test_db_failure_after_platform_receipt_recovers_without_duplicate_generation(
    tmp_path, monkeypatch
):
    settings = Settings(_env_file=None, data_dir=tmp_path, merge_seconds=0)
    model = SyntheticModel()
    user = actor("qq", BOT, FRIEND)
    async with Store.open(tmp_path / "db") as store:
        await store.register(user)
        await store.set_state(user, "allowed")
        await store.consent(user)
        original = store.record_chat
        first = True

        async def fail_once(*args, **kwargs):
            nonlocal first
            if first:
                first = False
                raise OSError("synthetic SQLite commit interruption")
            return await original(*args, **kwargs)

        monkeypatch.setattr(store, "record_chat", fail_once)
        service = CoreService(settings, store, model, receipt_seconds=0.2)
        async with client(service, QQ) as http:
            body = envelope("合成记号一")
            url = await submit(http, body)
            part = await claim(http, url)
            await accept(http, url, part)
            await until(lambda: http.get(url), lambda r: r.json()["state"] == "completed")
            assert (await http.post(url + "/reply")).status_code == 204
            assert await submit(http, body) == url
            assert len(model.calls) == 1
            history = await store.history(user, 3)
            assert len(history) == 1 and history[0][2] == part["text"]
        await service.close()


@pytest.mark.parametrize("previous", ["ready", "sending", "accepted"])
async def test_outbox_restart_uses_existing_reply_and_never_resends_sending(tmp_path, previous):
    location = tmp_path / "db"
    settings = Settings(_env_file=None, data_dir=tmp_path, merge_seconds=0)
    user = actor("qq", BOT, FRIEND)
    raw = envelope("合成记号二")
    inbound = Inbound.model_validate(raw)
    from bigfatfish.store import fingerprint
    from bigfatfish.unified.journal import Journal

    async with Store.open(location) as store:
        await store.register(user)
        await store.set_state(user, "allowed")
        await store.consent(user)
        journal = Journal(store)
        key = fingerprint("qq", inbound.account, inbound.sender, inbound.message_id)
        row = await journal.insert(
            "qq", user, key, fingerprint(inbound.model_dump_json()), inbound.model_dump_json()
        )
        ident = row[0]
        await journal.begin([ident], "default")
        await journal.propose(
            ident,
            {
                "question": inbound.text,
                "version": 1,
                "usage": None,
                "params": {"origin": key, "revision": ""},
            },
        )
        part = (await journal.stage(ident, ["已持久化回复"]))[0]
        if previous != "ready":
            await journal.transition(part[0], "ready", "sending")
            if previous == "accepted":
                await journal.transition(part[0], "sending", "accepted")

    async with Store.open(location) as reopened:
        model = SyntheticModel()
        service = CoreService(settings, reopened, model, receipt_seconds=0.25)
        async with client(service, QQ) as http:
            url = await submit(http, raw)
            assert url.endswith(ident)
            if previous == "ready":
                reply = await claim(http, url)
                assert reply["id"] == part[0]
                await accept(http, url, reply)
            status = await until(lambda: http.get(url), lambda r: r.json()["state"] != "pending")
            assert status.json()["phase"] == ("unknown" if previous == "sending" else "completed")
            assert (await http.post(url + "/reply")).status_code == 204
            history = await reopened.history(user, 3)
            assert len(history) == (0 if previous == "sending" else 1)
            assert len(model.calls) == 0
        await service.close()


async def test_batch_receipt_and_completed_cache_do_not_occupy_capacity(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, merge_seconds=0.06, queue_size=16)
    user = actor("qq", BOT, FRIEND)
    async with Store.open(tmp_path / "db") as store:
        await store.register(user)
        await store.set_state(user, "allowed")
        await store.consent(user)
        service = CoreService(settings, store, SyntheticModel(), receipt_seconds=0.3)
        async with client(service, QQ) as http:
            urls = [await submit(http, envelope("碎片消息", key=str(i))) for i in range(3)]
            part = await claim(http, urls[-1])
            await accept(http, urls[-1], part, "rejected")
            for url in urls:
                response = await until(
                    lambda url=url: http.get(url), lambda r: r.json()["state"] != "pending"
                )
                assert response.json()["phase"] == "failed"
                assert urls[-1].endswith(response.json()["batch_id"])
            for i in range(service.capacity * 8 + 1):
                await store._write(
                    "INSERT INTO inbound_tasks VALUES (?,?,?,?,'x',NULL,'','completed',NULL,NULL,1,1,1)",
                    (f"historical{i}", "qq", user, f"historical{i}"),
                )
            url = await submit(http, envelope("/status", key="after-history"))
            await accept(http, url, await claim(http, url))
        await service.close()


async def test_unconsented_plaintext_and_revocation_are_erased(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, merge_seconds=0)
    user = actor("qq", BOT, FRIEND)
    async with Store.open(tmp_path / "db") as store:
        service = CoreService(settings, store, SyntheticModel(), receipt_seconds=0.2)
        async with client(service, QQ) as http:
            url = await submit(http, envelope("未同意样本", key="without-consent"))
            result = await claim(http, url)
            assert (await store._rows("SELECT payload FROM inbound_tasks")) == [(None,)]
            assert (await store._rows("SELECT body FROM outbound_parts")) == [(None,)]
            await accept(http, url, result)
            await until(lambda: http.get(url), lambda r: r.json()["state"] != "pending")
            await store.set_state(user, "allowed")
            await store.consent(user)
            url = await submit(http, envelope("已同意样本", key="after-consent"))
            await until(lambda: http.get(url), lambda r: r.json()["reply_ready"])
            await store._write("UPDATE users SET consent=0 WHERE id=?", (user,))
            assert (await http.post(url + "/reply")).status_code == 204
            assert (
                await store._rows("SELECT count(*) FROM inbound_tasks WHERE payload IS NOT NULL")
            ) == [(0,)]
            assert (
                await store._rows("SELECT count(*) FROM outbound_parts WHERE body IS NOT NULL")
            ) == [(0,)]
            assert (
                await store._rows("SELECT count(*) FROM task_commits WHERE proposal IS NOT NULL")
            ) == [(0,)]
        await service.close()


async def test_persona_disable_while_generation_is_in_flight(tmp_path):
    from test_unified_core_v2 import provision

    settings = provision(tmp_path)
    started, release = asyncio.Event(), asyncio.Event()
    user = actor("qq", BOT, FRIEND)

    class WaitingModel(SyntheticModel):
        async def complete(self, messages, **options):
            started.set()
            await release.wait()
            return await super().complete(messages, **options)

    async with Store.open(tmp_path / "db") as store:
        await store.register(user)
        await store.set_state(user, "allowed")
        await store.consent(user)
        await store.grant_persona(user, "ace_taffy", True)
        await store.select_persona(user, "ace_taffy")
        service = CoreService(settings, store, WaitingModel(), receipt_seconds=0.2)
        async with client(service, QQ) as http:
            url = await submit(http, envelope("合成消息等待"))
            async with asyncio.timeout(1):
                await started.wait()
            await store.set_persona_availability("ace_taffy", False)
            release.set()
            await until(lambda: http.get(url), lambda r: r.json()["state"] != "pending")
            assert (await http.post(url + "/reply")).status_code == 204
            assert await store.history(user, 2, persona_id="ace_taffy") == []
        await service.close()


def test_process_exit_after_claim_never_resends(tmp_path):
    import os
    import socket
    import subprocess
    import sys
    import time

    import httpx

    state = tmp_path / "core"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = os.environ | {"BFF_V2_QQ_TOKEN": QQ}
    command = [
        sys.executable,
        "-m",
        "bigfatfish.unified.cli",
        "core",
        "--demo",
        "--data-dir",
        str(state),
        "--port",
        str(port),
    ]

    def start(http):
        process = subprocess.Popen(
            command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail("demo server exited before readiness")
            try:
                if http.get("/health").is_success:
                    return process
            except httpx.ConnectError:
                pass
            time.sleep(0.01)
        process.kill()
        process.wait(timeout=5)
        pytest.fail("demo server did not start")

    def wait_for(http, path, condition, method="GET"):
        for _ in range(200):
            response = http.request(method, path)
            if condition(response):
                return response
            time.sleep(0.01)
        pytest.fail("real local task did not reach the requested phase")

    with httpx.Client(
        base_url=f"http://127.0.0.1:{port}",
        headers={"Authorization": f"Bearer {QQ}"},
        trust_env=False,
        timeout=2,
    ) as http:
        process = start(http)
        try:
            body = envelope("/status", key="synthetic-process-kill")
            first = http.post("/v2/messages", json=body)
            assert first.status_code == 202
            identifier = first.json()["id"]
            task = f"/v2/tasks/{identifier}"
            wait_for(http, task + "/reply", lambda response: response.status_code == 200, "POST")
        finally:
            process.kill()
            process.wait(timeout=5)

        process = start(http)
        try:
            assert http.post("/v2/messages", json=body).json()["id"] == identifier
            response = wait_for(http, task, lambda r: r.json()["phase"] == "unknown")
            assert response.json()["state"] == "failed"
            assert http.post(task + "/reply").status_code == 204
        finally:
            process.terminate()
            process.wait(timeout=10)
