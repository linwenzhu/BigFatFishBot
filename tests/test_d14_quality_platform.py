import io
import json
import sqlite3
import time
from dataclasses import replace

import pytest
from openpyxl import load_workbook
from test_d13_unified_fastapi import KEY, TOKENS, admin_do, admin_login, allow, client, setup_core
from test_durable_v2 import accept, claim, submit, until
from test_unified_core_v2 import BOT, FRIEND, QQ, SyntheticModel, actor, envelope, provision
from test_unified_core_v2 import client as one_channel

from bigfatfish.model import Completion
from bigfatfish.quality import Quality, export
from bigfatfish.quality_platform import encode_export
from bigfatfish.settings import Settings
from bigfatfish.store import Store
from bigfatfish.unified.api import create_app
from bigfatfish.unified.directory import Deployment
from bigfatfish.unified.service import CoreService
from research.dialogue_quality.d14_expression import EXAMPLES, Index, compare
from research.dialogue_quality.d14_review import ARMS, freeze, prepare


class QualityModel(SyntheticModel):
    async def complete(self, messages, **options):
        self.calls.append(messages)
        text = "abcdefghijklmnop qrstuvwxyz next fragment"
        if options.get("json_mode"):
            text = json.dumps({"reply": text})
        return Completion(text, 30, 10, model_version="qa-actual")


@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("second", ["accepted", "unknown"])
async def test_capture_matches_receipts_with_or_without_commit_interruption(
    tmp_path, monkeypatch, crash, second
):
    settings = Settings(
        _env_file=None, data_dir=tmp_path, merge_seconds=0, agent_tools_enabled=False
    )
    user = actor("qq", BOT, FRIEND)
    model = QualityModel()
    async with Store.open(tmp_path / "app.sqlite3") as store:
        await allow(store, user)
        service = CoreService(settings, store, model, receipt_seconds=0.5)
        record = store.record_chat
        fail = crash

        async def transient(*args, **kwargs):
            nonlocal fail
            if fail:
                fail = False
                raise OSError("synthetic commit interruption")
            return await record(*args, **kwargs)

        monkeypatch.setattr(store, "record_chat", transient)
        async with one_channel(service, QQ) as http:
            opt = await submit(http, envelope("/quality consent", key="consent"))
            receipt = await claim(http, opt)
            assert "已开启" in receipt["text"]
            await accept(http, opt, receipt)
            await until(lambda: http.get(opt), lambda r: r.json()["state"] != "pending")
            url = await submit(
                http, envelope("合成输入", key="turn") | {"chunk_bytes": 20, "max_parts": 2}
            )
            first = await claim(http, url)
            await accept(http, url, first)
            part = await claim(http, url)
            await accept(http, url, part, second)
            await until(lambda: http.get(url), lambda r: r.json()["state"] != "pending")
            await accept(http, url, first)
            assert (await http.post(url + "/reply")).status_code == 204
            assert len(model.calls) == 1
            fragments = [first["text"]] + ([part["text"]] if second == "accepted" else [])
            [(raw_reply, packed, lengths)] = await store._rows(
                "SELECT reply,metadata,parts FROM quality_turns JOIN quality_capture USING(event_id)"
            )
            assert raw_reply == "\n".join(fragments) and json.loads(lengths) == list(
                map(len, fragments)
            )
            info = json.loads(packed)
            assert info["delivery"] == ("accepted" if second == "accepted" else "partial_unknown")
            assert (
                info["channel"] == "qq"
                and info["actual_model"] == "qa-actual"
                and info["engine"] == "legacy"
            )
            vote = await submit(http, envelope("/good 合成备注", key="vote"))
            await accept(http, vote, await claim(http, vote))
            await until(lambda: http.get(vote), lambda r: r.json()["state"] != "pending")
            change = await submit(http, envelope("/bad 更正为差评", key="vote2"))
            await accept(http, change, await claim(http, change))
            await until(lambda: http.get(change), lambda r: r.json()["state"] != "pending")
            assert await store._rows("SELECT kind,note FROM quality_feedback") == [
                ("bad", "更正为差评")
            ]
            assert len(model.calls) == 1
        await service.close()


async def test_withdraw_wipes_journal_draft_and_review_at_expiry(tmp_path):
    user = actor("qq", BOT, FRIEND)
    now = int(time.time())
    async with Store.open(tmp_path / "app.sqlite3") as store:
        await allow(store, user)
        quality = Quality(store)
        await quality.command(user, "default", "/quality", "consent", allowed=True)
        row = (await store._rows("SELECT enabled_at FROM quality_permission"))[0]
        assert row[0] in {now, now + 1}
        core = CoreService(Settings(_env_file=None, data_dir=tmp_path), store, SyntheticModel())
        journal = core.journal
        job = await journal.insert("qq", user, "synthetic-origin", "digest", "合成输入")
        await journal.begin([job[0]], "default")
        await journal.propose(
            job[0], {"quality_draft": {"question": "待撤回"}, "question": "普通运行内容"}
        )
        assert "quality_draft" in (await journal.proposal(job[0]))
        await quality.command(user, "default", "/quality", "withdraw", allowed=True)
        assert "quality_draft" not in (await journal.proposal(job[0]))
        await quality.command(user, "default", "/quality", "consent", allowed=True)
        await journal.propose(job[0], {"quality_draft": {"question": "旧任务不能恢复"}})
        assert "quality_draft" not in (await journal.proposal(job[0]))
        assert not await store._rows("SELECT event_id FROM quality_turns")
        await store.record_chat(
            user,
            "default",
            1,
            "合成输入",
            "合成回复",
            ("qa", 1, 1),
            quality=("合成输入", "合成回复", "hash"),
        )
        (event,) = (await store._rows("SELECT event_id FROM quality_turns"))[0]
        await store._write("INSERT INTO quality_review VALUES (?,'reviewed','[]','','')", (event,))
        await store._write(
            "INSERT INTO quality_candidate VALUES ('case',?,1,'regression','{}',?)", (event, now)
        )
        await store._write("UPDATE quality_turns SET created=?", (now - 30 * 86400,))
        await store.expire_quality()
        for table in ("quality_turns", "quality_review", "quality_candidate"):
            assert not await store._rows(f"SELECT * FROM {table}")
        await core.close()


async def test_quality_admin_authorizes_and_audits_each_scope(tmp_path):
    async with Store.open(":memory:") as qq, Store.open(":memory:") as wx:
        directory = await setup_core(provision(tmp_path), qq, wx, SyntheticModel())
        ids = {}
        for lane, store in (("qq", qq), ("ilink", wx)):
            user = actor(lane, BOT, FRIEND)
            await allow(store, user)
            await Quality(store).command(user, "default", "/quality", "consent", allowed=True)
            meta = {
                "generated_at": int(time.time()),
                "channel": lane,
                "engine": "legacy",
                "actual_model": "qa",
                "reply_chars": 5,
                "parts": 1,
            }
            await store.record_chat(
                user,
                "default",
                1,
                f"{lane} 私有提问",
                "合成测试回复",
                ("qa", 5, 5),
                quality=(f"{lane} 私有提问", "合成测试回复", "revision"),
                quality_capture=(meta, [6]),
            )
            ids[lane] = (await store._rows("SELECT event_id FROM quality_turns"))[0][0]
        app = create_app(directory, TOKENS, admin_key=KEY)
        async with client(app) as http:
            assert (await http.get("/v2/admin/quality")).status_code == 401
            headers = await admin_login(http)
            overview = (await http.get("/v2/admin/overview")).json()
            for lane, token in TOKENS.items():
                assert overview["channels"][lane]["online"] is False
                status = await http.get(
                    "/v2/channel/health", headers={"Authorization": f"Bearer {token}"}
                )
                assert status.json()["online"] is False
            root = "/v2/admin/quality"
            results = await http.get(root + "/turns?channel=qq&actual_model=qa&offset=0")
            assert results.status_code == 200 and results.json()["total"] == 1
            assert "私有提问" not in results.text
            qq_meta = results.json()["rows"][0]
            assert (await http.get(root + "/turns/ilink/" + ids["qq"])).status_code == 404
            q_path = root + "/turns/qq/" + ids["qq"]
            view = await http.get(q_path)
            assert view.json()["question"] == "qq 私有提问"
            assert view.headers["cache-control"] == "no-store"
            target = {"channel": "qq", "task": ids["qq"]}
            review = target | {
                "action": "quality_review",
                "quality_review": {
                    "status": "reviewed",
                    "labels": ["回复过长"],
                    "rewrite": "简短修改",
                },
            }
            assert (
                await http.post(
                    "/v2/admin/confirmation", json=review, headers={"Origin": headers["Origin"]}
                )
            ).status_code == 403
            assert (await admin_do(http, headers, review)).status_code == 200
            assert (
                await admin_do(
                    http,
                    headers,
                    target | {"action": "quality_candidate", "candidate_kind": "regression"},
                )
            ).status_code == 200
            detail = (await http.get(q_path)).json()
            assert (
                detail["review_rewrite"] == "简短修改" and detail["candidates"][0]["version"] == 1
            )
            assert (await http.get(root + "/turns?dataset=rewrite&label=回复过长")).json()[
                "total"
            ] == 1
            base = {"action": "quality_export", "quality_filter": {"channel": "qq"}}
            assert (await admin_do(http, headers, base | {"quality_raw": True})).status_code == 422
            for fmt in ("json", "jsonl", "csv", "xlsx"):
                result = await admin_do(http, headers, base | {"quality_format": fmt})
                assert (
                    result.status_code == 200
                    and "attachment" in result.headers["content-disposition"]
                )
                assert "私有提问".encode() not in result.content
            raw = await admin_do(
                http,
                headers,
                base
                | {
                    "quality_raw": True,
                    "quality_filter": {"channel": "qq", "user": qq_meta["user"]},
                },
            )
            assert "qq 私有提问" in raw.text and "ilink 私有提问" not in raw.text
            assert {item["action"] for item in (await http.get("/v2/admin/events")).json()} >= {
                "quality_view",
                "quality_review",
                "quality_candidate",
                "quality_export",
            }
            await Quality(qq).command(
                actor("qq", BOT, FRIEND), "default", "/quality", "withdraw", allowed=True
            )
            assert (await http.get(q_path)).status_code == 404
            assert (await http.get(root)).json()["turns"] == 1
        await directory.close()


def test_formula_safe_exports_and_retrieval_scope():
    example = {"question": '=HYPERLINK("bad")', "reply": "正常", "count": 2}
    result, _ = encode_export([example], "xlsx")
    workbook = load_workbook(io.BytesIO(result))
    assert workbook.active["A3"].data_type == "s" and workbook.active["C3"].value == 2
    csv, _ = encode_export([example], "csv")
    assert "'=HYPERLINK" in csv.decode("utf-8-sig")
    with pytest.raises(ValueError):
        Index([replace(EXAMPLES[0], source="real_private")])
    with pytest.raises(ValueError):
        Index([replace(EXAMPLES[0], split="holdout")])
    stats = compare()["results"]
    assert stats["fts_bm25_concepts"]["top_3"] > stats["fts_bm25"]["top_3"]


async def test_additive_v11_quality_migration_keeps_old_records(tmp_path):
    db = tmp_path / "db"
    async with Store.open(db) as store:
        await allow(store, "scope")
        await Quality(store).command("scope", "default", "/quality", "consent", allowed=True)
        await store.record_chat(
            "scope",
            "default",
            1,
            "旧合成输入",
            "旧合成回复",
            ("old", 1, 1),
            quality=("旧合成输入", "旧合成回复", "old-digest"),
        )
        for sql in (
            "DROP TRIGGER quality_revoke_draft",
            "DROP TABLE quality_capture",
            "DROP TABLE quality_review",
            "DROP TABLE quality_candidate",
        ):
            await store._write(sql)
    async with Store.open(db) as store:
        assert await store._rows("PRAGMA user_version") == [(11,)]
        assert await store._rows("PRAGMA foreign_key_check") == []
        assert await store._rows("SELECT reply FROM quality_turns") == [("旧合成回复",)]
        assert await store._rows("SELECT event_id FROM quality_capture") == []
    (backup,) = (tmp_path / "backups").glob("pre-quality-*.sqlite3")
    with sqlite3.connect(backup) as old:
        assert old.execute("SELECT reply FROM quality_turns").fetchall() == [("旧合成回复",)]
        assert not old.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='quality_capture'"
        ).fetchone()


def test_d14_review_pairs_are_frozen_and_failures_retained(tmp_path):
    plan = freeze("candidate-fixture-1")
    sets = plan["cohorts"]
    assert not set(sets["independent_holdout"]) & (
        set(sets["development"]) | set(sets["human_rewrite"])
    )
    candidates = [
        dict(case_id=case["id"], arm=arm, plan_id=plan["plan_id"], status="failed")
        for case in plan["holdout"]
        for arm in ARMS
    ]
    with pytest.raises(ValueError):
        prepare(plan, candidates[:-1], tmp_path / "blind.json", tmp_path / "key.json")
    prepare(plan, candidates, tmp_path / "blind.json", tmp_path / "key.json")
    blind = json.loads((tmp_path / "blind.json").read_bytes())
    assert len(blind["rows"]) == 18 and all(row[3] == "本轮生成失败" for row in blind["rows"])
    assert "candidate-fixture-1" not in (tmp_path / "blind.json").read_text()


async def test_cli_export_leaves_no_output_if_audit_cannot_be_created(tmp_path):
    database, output = tmp_path / "quality.sqlite3", tmp_path / "export.jsonl"
    async with Store.open(database):
        pass
    output.with_name("export.jsonl.audit.json").touch()
    with pytest.raises(FileExistsError):
        export(database, "d" * 32, output, include_text=True)
    assert not output.exists()


def test_deployment_preserves_channel_plot_roots_and_output_limits(tmp_path):
    deployment = Deployment(
        qq=tmp_path / "qq",
        ilink=tmp_path / "wechat",
        limits=(2524, 5350000, 0),
        qq_policy={"plot_dir": tmp_path / "qq-private", "max_output_tokens": 650},
        ilink_policy={"plot_dir": tmp_path / "wx-private", "max_output_tokens": 1600},
    )
    base = Settings()
    for policy, path, limit in (
        (deployment.qq_policy, tmp_path / "qq-private", 650),
        (deployment.ilink_policy, tmp_path / "wx-private", 1600),
    ):
        settings = Settings.model_validate(base.model_dump() | policy.model_dump(exclude_none=True))
        assert (settings.plot_dir, settings.max_output_tokens) == (path, limit)
