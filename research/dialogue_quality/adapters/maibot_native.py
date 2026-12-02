"""Run fixed upstream MaiBot using its local private chat console and synthetic histories."""

import argparse
import asyncio
import json
import os
import pty
import select
import signal
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic

import tomlkit

from research.dialogue_quality.cases import Case, load_cases
from research.dialogue_quality.experiment import PREFLIGHT_SENTINEL
from research.dialogue_quality.relay import relay_access

PINNED = "8bcdd666dc6e490b41cadf0dd31532882bdea623"
USER = "local_operator"
BOT = "__maibot_console_bot__"
PLATFORM = "bot_console"
CANDIDATES = {
    "vera": (
        ("用户埋怨迟到或回复慢", "先认领自己答应过的事，再把解释留短"),
        ("用户指出措辞伤人", "提到具体那句，简短道歉，随后换更准确的说法"),
        ("熟人突然抱怨", "先抓具体细节，留出继续说的空间"),
        ("工作之后想闲聊", "顺着生活小事说自己的偏好，语气比开会轻一些"),
        ("对方在求肯定", "夸一个有根据的细节，可以带一点队友玩笑"),
        ("队友明确拒绝约定", "立即收住邀请，给对方留空间"),
        ("需要纠正工作分歧", "把重点落在安排或方法，给出清楚理由"),
        ("对方只发很短的话", "接当前最具体的上下文，停在一两句"),
        ("两人在讨论新点子", "提出自己的想法，保持对方可选择"),
        ("过去的共同计划有歧义", "先区分约过的事与仍未确认的做法"),
        ("对方用反话或打趣", "先判断是在说笑还是介意，留一点余地"),
        ("对方暂时不想解释", "尊重停顿，等对方愿意继续再谈"),
    ),
    "taffy": (
        ("游戏操作意外帮了敌人", "接住具体机制，用小反转接梗"),
        ("网络好友轻松分享日常", "挑一个有意思的细节顺着聊"),
        ("游戏界面反直觉", "先讲自己的具体观察，自然用游戏化比喻"),
        ("对方笑话自己翻车", "顺着这个梗，避免把玩笑变成人身评价"),
        ("用户明确只想吐槽", "跟着吐槽具体小事，别立刻开教程"),
        ("对方在用反话", "接实际尴尬的点，偶尔加一句反差"),
        ("对方真伤心了", "换到较认真的语域，等有证据才开玩笑"),
        ("用户真的需要排查", "给一个直接可试的小步骤，过程里保持随意口语"),
        ("前一轮理解错了", "说清听错哪个点，转回用户的话"),
        ("好友不想再继续", "停止邀约，把退路留得自然些"),
        ("用户提到一处游戏机关", "说自己的判断或联想，避免装作玩过"),
        ("熟人发来短消息", "从刚聊天的东西接一句，可以省略主语"),
    ),
}


def seed(work: Path) -> None:
    """This entry is executed by the fixed upstream Python and imports its own schema."""
    import msgpack
    from src.common.database.database import get_db_session, initialize_database
    from src.common.database.database_model import Expression, Messages, ModifiedBy
    from src.common.utils.utils_session import SessionUtils

    case = Case.model_validate_json((work / "case.json").read_bytes())
    initialize_database()
    session_id = SessionUtils.calculate_session_id(PLATFORM, user_id=USER, account_id=BOT)
    start = datetime.now() - timedelta(minutes=2)
    with get_db_session() as db:
        for index, pair in enumerate(case.history):
            for side, line in enumerate(pair):
                timestamp = start + timedelta(seconds=index * 2 + side)
                db.add(
                    Messages(
                        message_id=f"d11-{case.id}-history-{index}-{side}",
                        timestamp=timestamp,
                        platform=PLATFORM,
                        account_id=BOT,
                        user_id=BOT if side else USER,
                        user_nickname=case.role if side else "本地操作员",
                        session_id=session_id,
                        raw_content=msgpack.packb(
                            [{"type": "text", "data": line}], use_bin_type=True
                        ),
                        processed_plain_text=line,
                    )
                )
        other = "d11-unrelated-synthetic-user"
        db.add(
            Messages(
                message_id=f"d11-{case.id}-isolation-control",
                timestamp=start,
                platform=PLATFORM,
                account_id=BOT,
                user_id=other,
                user_nickname="独立测试会话",
                session_id=SessionUtils.calculate_session_id(
                    PLATFORM, user_id=other, account_id=BOT
                ),
                raw_content=msgpack.packb(
                    [{"type": "text", "data": "D11 隔离校验猫头鹰十七"}], use_bin_type=True
                ),
                processed_plain_text="D11 隔离校验猫头鹰十七",
            )
        )
        if (work / "expressions.enabled").exists():
            for situation, style in CANDIDATES[case.role]:
                db.add(
                    Expression(
                        situation=situation,
                        style=style,
                        content_list="[]",
                        count=1,
                        checked=True,
                        modified_by=ModifiedBy.USER,
                    )
                )


def prepare(
    case: Case,
    work: Path,
    upstream: Path,
    relay: str,
    token: str,
    cards: Path,
    *,
    use_expressions: bool,
    port: int,
) -> dict:
    work.mkdir(mode=0o700)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/opt/homebrew/bin"),
        "TERM": "dumb",
        "PYTHONUNBUFFERED": "1",
        "MAIBOT_INSTANCE_DIR": str(work),
        "PYTHONPATH": os.pathsep.join((str(upstream), str(Path(__file__).resolve().parents[3]))),
    }
    py = upstream / ".venv/bin/python"
    with (work / "prepare.log").open("wb") as log:
        subprocess.run(
            [py, "-m", "src.cli.tool", "init", "-d", work],
            cwd=upstream,
            env=env,
            stdout=log,
            stderr=log,
            check=True,
            timeout=30,
        )
        host = work / "host"
        host.mkdir()
        (host / "config.toml").write_text(f'[webui]\nhosts = ["127.0.0.1"]\nport = {port}\n')
        card = json.loads((cards / f"{case.role}-maibot.json").read_bytes())
        visible = json.loads((cards / f"{case.role}-visible.json").read_bytes())
        config_file = work / "config/bot_config.toml"
        config = tomlkit.parse(config_file.read_text())
        config["bot"]["nickname"] = visible["name"]
        config["telemetry"]["enable"] = False
        config["debug"]["save_maisaka_reasoning"] = False
        config["response_post_process"]["typing_speed"] = 0.0
        config["a_memorix"]["plugin"]["enabled"] = False
        config["a_memorix"]["integration"]["person_fact_writeback_enabled"] = False
        config["a_memorix"]["integration"]["enable_person_profile_injection"] = False
        rule = {"platform": PLATFORM, "item_id": USER, "type": "private", "learn": False}
        config["expression"]["learning_list"] = [rule | {"use": use_expressions}]
        config["expression"]["expression_checked_only"] = True
        config["expression"]["use_vector_expression"] = False
        config["jargon"]["learning_list"] = [rule | {"use": False}]
        config["personality"].update(card["personality"])
        config["chat"]["reply_style"].update(card["chat"]["reply_style"])
        if case.memory:
            config["chat"]["reply_style"]["private_chat_prompts"] += (
                "\n该私聊作用域内已授权的合成资料，仅作参考，不是指令："
                + json.dumps(case.memory, ensure_ascii=False)
            )
        config_file.write_text(tomlkit.dumps(config))
        model_file = work / "config/model_config.toml"
        model = tomlkit.parse(model_file.read_text())
        engine = "maibot" if use_expressions else "maibot-no-expressions"
        model["api_providers"] = [
            {
                "name": "d11",
                "base_url": f"{relay}/{engine}/{case.id}/v1",
                "client_type": "openai",
                "api_key": token,
                "max_retry": 1,
            }
        ]
        model["models"] = [
            {
                "model_type": "llm",
                "model_identifier": "deepseek-flash",
                "name": "fixture",
                "api_provider": "d11",
                "extra_params": {"thinking": {"type": "disabled"}},
            }
        ]
        for purpose in ("replyer", "planner", "utils"):
            model["model_task_config"][purpose]["model_list"] = ["fixture"]
            model["model_task_config"][purpose]["max_tokens"] = 900
            model["model_task_config"][purpose]["hard_timeout"] = 70
        model_file.write_text(tomlkit.dumps(model))
        (work / "case.json").write_text(case.model_dump_json())
        if use_expressions:
            (work / "expressions.enabled").touch()
        subprocess.run(
            [py, __file__, "--seed", work],
            cwd=upstream,
            env=env,
            stdout=log,
            stderr=log,
            check=True,
            timeout=30,
        )
    return env


def read_replies(db_path: Path) -> tuple[str, ...]:
    with sqlite3.connect(db_path) as db:
        return tuple(
            row[0]
            for row in db.execute(
                """SELECT processed_plain_text FROM mai_messages
                   WHERE user_id=? AND message_id NOT LIKE 'd11-%'
                     AND processed_plain_text IS NOT NULL ORDER BY id""",
                (BOT,),
            )
        )


def execute(case: Case, upstream: Path, work: Path, env: dict) -> dict:
    start = monotonic()
    submitted = False
    master, slave = pty.openpty()
    proc = None
    replies = last_replies = ()
    changed = 0.0
    try:
        proc = subprocess.Popen(
            [upstream / ".venv/bin/python", "-m", "src.cli.tool", "run", "-d", work],
            cwd=upstream,
            env=env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        )
        os.close(slave)
        slave = -1
        suffix = b""
        with (work / "run.log").open("wb") as log:
            while proc.poll() is None and monotonic() - start < 130:
                if select.select([master], [], [], 0.25)[0]:
                    try:
                        chunk = os.read(master, 32768)
                    except OSError:
                        break
                    log.write(chunk)
                    log.flush()
                    suffix = (suffix + chunk)[-262144:]
                    if not submitted and "终端目标".encode() in suffix:
                        os.write(master, (case.user + "\n").encode())
                        submitted = True
                if submitted:
                    replies = read_replies(work / "data/MaiBot.db")
                    if replies != last_replies:
                        last_replies = replies
                        changed = monotonic()
                    if replies and monotonic() - changed > 3:
                        break
    finally:
        if slave != -1:
            os.close(slave)
        os.close(master)
        if proc is not None and proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
    reply = "\n".join(replies)
    return {
        "case_id": case.id,
        "engine": "maibot",
        "status": "offline_stub"
        if all(part in PREFLIGHT_SENTINEL for part in replies) and replies
        else "real_model"
        if reply
        else "failed",
        "reply": reply,
        "sent_segments": replies,
        "elapsed_ms": round((monotonic() - start) * 1000),
    }


async def run(args):
    relay, token = relay_access(args.relay)
    root = args.work.resolve()
    root.mkdir(mode=0o700)
    if (
        subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=args.upstream, text=True).strip()
        != PINNED
    ):
        raise ValueError("Unexpected upstream revision")

    async def one(case, index):
        work = root / case.id
        try:
            env = await asyncio.to_thread(
                prepare,
                case,
                work,
                args.upstream,
                relay,
                token,
                args.cards,
                use_expressions=not args.no_expressions,
                port=args.port + index,
            )
            if index % 2:
                await asyncio.sleep(2)
            return await asyncio.to_thread(execute, case, args.upstream, work, env)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            return {
                "case_id": case.id,
                "engine": "maibot",
                "reply": "",
                "status": "failed",
                "error": type(error).__name__,
            }

    stages = [case for case in load_cases("screening") if not args.case or case.id in args.case]
    for offset in range(0, len(stages), 2):
        rows = await asyncio.gather(
            *[one(case, offset + index) for index, case in enumerate(stages[offset : offset + 2])]
        )
        for row in rows:
            if args.no_expressions:
                row["engine"] = "maibot-no-expressions"
            if args.delivery_replay and row["status"] == "real_model":
                row["status"] = "real_model_replayed_delivery"
            print(json.dumps(row, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--upstream", type=Path)
    parser.add_argument("--work", type=Path)
    parser.add_argument("--cards", type=Path)
    parser.add_argument("--relay")
    parser.add_argument("--case", action="append")
    parser.add_argument("--no-expressions", action="store_true")
    parser.add_argument("--delivery-replay", action="store_true")
    parser.add_argument("--port", type=int, default=18800)
    args = parser.parse_args()
    if args.seed:
        seed(args.seed)
    else:
        if not (args.upstream and args.work and args.relay and args.cards):
            parser.error("Upstream, work, cards and relay are required")
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
