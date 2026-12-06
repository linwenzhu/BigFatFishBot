import sqlite3

from scripts.d16_drain import drain, snapshot


def make_db(path, *, pending=0, undelivered=0, uncommitted=0):
    connection = sqlite3.connect(path)
    connection.executescript(
        "CREATE TABLE inbound_tasks(id TEXT PRIMARY KEY, phase TEXT NOT NULL);"
        "CREATE TABLE outbound_parts(task_id TEXT, position INTEGER, outcome TEXT);"
        "CREATE TABLE task_commits(task_id TEXT PRIMARY KEY, proposal TEXT, committed INTEGER);"
    )
    for index in range(pending):
        connection.execute("INSERT INTO inbound_tasks VALUES(?, 'processing')", (f"t{index}",))
    for index in range(undelivered):
        connection.execute("INSERT INTO outbound_parts VALUES(?, 0, 'ready')", (f"t{index}",))
    for index in range(uncommitted):
        connection.execute("INSERT INTO task_commits VALUES(?, 'p', 0)", (f"t{index}",))
    connection.commit()
    connection.close()


def test_snapshot_counts_and_read_only(tmp_path):
    path = tmp_path / "bot.sqlite3"
    make_db(path, pending=1, undelivered=2, uncommitted=1)
    state = snapshot(path)
    assert state["pending"] == 1
    assert state["undelivered"] == 2
    assert state["uncommitted"] == 1
    assert state["empty"] is False
    assert state["integrity"] == "ok"


def test_drain_success_after_adapters_stopped(tmp_path):
    path = tmp_path / "bot.sqlite3"
    make_db(path, pending=1)
    events = []

    def stop():
        events.append("stop")
        connection = sqlite3.connect(path)
        connection.execute("DELETE FROM inbound_tasks")
        connection.commit()
        connection.close()

    result = drain(
        [path],
        stop_adapters=stop,
        start_adapters=lambda: events.append("start"),
        timeout=5,
        interval=0,
        clock=lambda: 0.0,
    )
    assert result["ok"] is True
    assert result["attempts"] == 1
    assert events == ["stop"]


def test_drain_timeout_restarts_adapters(tmp_path):
    path = tmp_path / "bot.sqlite3"
    make_db(path, undelivered=1)
    events = []
    now = [0.0]

    def clock():
        now[0] += 1.0
        return now[0]

    result = drain(
        [path],
        stop_adapters=lambda: events.append("stop"),
        start_adapters=lambda: events.append("start"),
        timeout=2,
        interval=0,
        clock=clock,
        sleep=lambda _seconds: None,
    )
    assert result["ok"] is False
    assert result["reason"] == "drain_timeout"
    assert result["adapters_restarted"] is True
    assert events[:2] == ["stop", "start"]
    assert snapshot(path)["undelivered"] == 1
