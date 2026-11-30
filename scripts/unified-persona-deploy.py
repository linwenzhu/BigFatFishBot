"""Plan a unified iLink service; stage only while both source directories are locked."""

import argparse
import fcntl
import json
import os
import plistlib
from contextlib import ExitStack
from pathlib import Path

from bigfatfish.channels.ilink import read_credentials
from bigfatfish.files import atomic_write, private_dir, read_private
from bigfatfish.merge import read_only, rehearsal
from bigfatfish.settings import Settings
from bigfatfish.store import fingerprint

LABEL = "com.bigfatfishbot.unified.ilink"
SOURCES = {"owner": 1, "friend1": 1, "friend2": 0}


def topology(roots):
    expected = set(SOURCES)
    observed = set()
    actors = {}
    for index, root in enumerate(roots):
        managed = {p.stem for p in (root / "ilink").glob("*.json")}
        if managed & observed or managed != {
            name for name, source in SOURCES.items() if index == source
        }:
            raise ValueError("有效账号分布不符或存在交叉轮询风险")
        observed |= managed
        for name in managed:
            cred = read_credentials(root / "ilink" / f"{name}.json")
            if not cred.user_id:
                raise ValueError("绑定账号缺少可信用户标识")
            read_private(root / "ilink-cursors" / name)
            actors[name] = fingerprint("ilink", cred.bot_id, cred.user_id)[:32]
    if observed != expected or len(set(actors.values())) != len(expected):
        raise ValueError("账号标识缺失或发生冲突")
    return actors


def candidate_acl(database, actors):
    with read_only(database) as connection:
        rows = {}
        for label, actor in actors.items():
            row = connection.execute(
                "SELECT state,consent,coalesce(persona_id,'default') FROM users "
                "LEFT JOIN persona_selection ON id=user_id WHERE id=?",
                (actor,),
            ).fetchone()
            if not row or row[2] != ("default" if label == "friend2" else "shen_jianwei"):
                raise ValueError("候选数据库的人格选择与账号映射不一致")
            rows[label] = {"state": row[0], "consent": bool(row[1]), "persona": row[2]}
    return rows


def launch_file(destination, runtime, executable):
    cfg = {
        "Label": LABEL,
        "ProgramArguments": [str(executable), "run", "--channel", "ilink"],
        "WorkingDirectory": str(runtime),
        "EnvironmentVariables": {
            "DATA_DIR": str(runtime),
            "PERSONA_DIR": str(runtime / "roles"),
            "PLOT_DIR": str(runtime / "plot"),
        },
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ExitTimeOut": 100,
        "StandardOutPath": str(runtime / "service.jsonl"),
        "StandardErrorPath": str(runtime / "service.jsonl"),
    }
    atomic_write(destination, plistlib.dumps(cfg).decode())


def stopped(locks, roots):
    for root in roots:
        descriptor = os.open(root / "instance.lock", os.O_RDONLY | os.O_NOFOLLOW)
        locks.callback(os.close, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def main():
    parser = argparse.ArgumentParser()
    for name in ("original", "trial", "output", "runtime", "executable"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--stage-after-approved-stop", action="store_true")
    args = parser.parse_args()
    roots = (args.original.resolve(strict=True), args.trial.resolve(strict=True))
    requested_output = args.output.absolute()
    output = requested_output.resolve()
    if any(output.is_relative_to(root) or root.is_relative_to(output) for root in roots):
        raise ValueError("准备目录需独立于两套运行数据")
    runtime, executable = args.runtime.resolve(), args.executable.resolve()
    if any(runtime.is_relative_to(root) or root.is_relative_to(runtime) for root in roots):
        raise ValueError("新服务目录需独立于现有服务")
    with ExitStack() as stack:
        if args.stage_after_approved_stop:
            stopped(stack, roots)
        actors = topology(roots)
        output.mkdir(mode=0o700)
        launch_file(output / f"{LABEL}.plist", runtime, executable)
        states = None
        if args.candidate:
            states = candidate_acl(args.candidate, actors)
        if args.stage_after_approved_stop:
            stage(output, roots, actors)
            states = candidate_acl(output / "data" / "bot.sqlite3", actors)
        print(
            json.dumps(
                {
                    "accounts": sorted(actors),
                    "roles": states,
                    "staged": args.stage_after_approved_stop,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


def stage(output, roots, actors):
    import sqlite3
    from contextlib import closing

    original = Settings(_env_file=roots[0].parent / ".env")
    trial = Settings(_env_file=roots[1] / ".env")
    if actors["owner"] not in original.admin_ids | trial.admin_ids:
        raise ValueError("找不到主人的现有管理员授权")
    rehearsal(
        roots[0] / "bot.sqlite3",
        roots[1] / "bot.sqlite3",
        output / "data",
        (original.input_price_micros_per_million, original.output_price_micros_per_million),
    )
    data = output / "data"
    candidate_acl(data / "bot.sqlite3", actors)
    with closing(sqlite3.connect(data / "bot.sqlite3")) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executemany(
            "INSERT OR IGNORE INTO persona_grants VALUES (?,'shen_jianwei')",
            [(actors["owner"],), (actors["friend1"],)],
        )
    for name, index in SOURCES.items():
        for directory, filename in (("ilink", name + ".json"), ("ilink-cursors", name)):
            atomic_write(
                private_dir(data / directory) / filename,
                read_private(roots[index] / directory / filename),
            )
    # Credentials and key-bearing environment never enter the service plan or its stdout.
    if not original.deepseek_api_key:
        raise ValueError("原环境缺少 DeepSeek Key")
    active_config = original.model_dump(
        mode="json",
        exclude_none=True,
        exclude={
            "data_dir",
            "persona_dir",
            "plot_dir",
            "deepseek_api_key",
            "admin_ids",
            "wecom_secret",
            "wecom_callback_token",
            "wecom_encoding_aes_key",
        },
    )
    active_config.update(
        admin_ids=[actors["owner"]],
        deepseek_api_key=original.deepseek_api_key.get_secret_value(),
        experimental_director=False,
        persona_test_mode=False,
    )
    atomic_write(
        data / ".env",
        "\n".join(
            f"{key.upper()}={json.dumps(json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value, ensure_ascii=False)}"
            for key, value in active_config.items()
        )
        + "\n",
    )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f"部署准备未完成 · {type(error).__name__}") from None
