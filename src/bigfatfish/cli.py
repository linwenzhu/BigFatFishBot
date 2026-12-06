import argparse
import asyncio
import fcntl
import json
import logging
import os
import signal
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from pydantic import ValidationError

from .bot import Bot
from .budget import BudgetExceeded, ModelBudget
from .channels import ilink, wecom
from .dispatcher import Dispatcher
from .files import backup_database as backup
from .files import private_dir, read_private
from .messages import Message
from .model import Completion, ModelUnavailable
from .model_provider import build_model
from .providers.deepseek import native_search_model
from .settings import Settings
from .store import Store
from .unified.admin_auth import set_password

log = logging.getLogger(__name__)


class JSONLog(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": record.msg,
        }
        for key in (
            "channel",
            "error_type",
            "attempt",
            "platform_code",
            "platform_error_code",
            "http_status",
            "has_message_id",
            "account_alias",
            "purpose",
            "elapsed_ms",
            "input_tokens",
            "output_tokens",
            "database_version",
            "engine",
            "engine_stage",
            "engine_health",
            "persona_id",
            "persona_version",
            "reply_layout",
            "reply_chars",
            "reply_parts",
            "part_chars",
            "first_ack_ms",
            "delivery_state",
            "accepted_parts",
            "rejected_parts",
            "unknown_parts",
            "private_config",
            "module_token_estimates",
            "pending_turns",
            "archive_failures",
            "tool",
            "tool_error",
            "tool_request",
            "tool_route",
            "tool_loops",
            "model_calls",
            "source_count",
        ):
            if key in record.__dict__:
                data[key] = record.__dict__[key]
        return json.dumps(data, ensure_ascii=False)


class DemoModel:
    name = "console-demo"

    async def complete(self, messages, *, max_tokens, json_mode=False, **options):
        reply = "本地演练回复：" + messages[-1]["content"]
        return Completion(json.dumps({"reply": reply}, ensure_ascii=False) if json_mode else reply)


@contextmanager
def instance_lock(root: Path):
    fd = os.open(root / "instance.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("该数据目录已有机器人或扫码进程运行") from None
        yield


async def probe(messages: list[Message]) -> None:
    for message in messages:
        if message.text.strip() == "/ping":
            await message.reply(f"pong\n申请编号 {message.user}", 0)


async def console(dispatcher: Dispatcher, stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    stream = asyncio.StreamReader(limit=65536)
    transport, _ = await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(stream), sys.stdin
    )
    print("本地终端已启动。输入 /status 查看申请编号，/quit 退出。", flush=True)

    async def reply(text: str, _: int) -> None:
        print(text, flush=True)

    try:
        while not stop.is_set():
            reading = asyncio.create_task(stream.readline())
            stopping = asyncio.create_task(stop.wait())
            _, pending = await asyncio.wait(
                {reading, stopping}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            if stop.is_set():
                return
            data = reading.result()
            text = data.decode(errors="replace").strip()
            if not data or text == "/quit":
                return
            if text:
                done = await dispatcher.submit(
                    Message(
                        channel="console",
                        account="local",
                        sender="operator",
                        message_id=uuid.uuid4().hex,
                        text=text,
                        reply=reply,
                    )
                )
                if not await done:
                    print("命令处理失败，请检查日志。", file=sys.stderr)
    finally:
        transport.close()


async def maintain_quality(store: Store, stop: asyncio.Event) -> None:
    while not stop.is_set():
        await store.expire_quality()
        await store.expire_tool_dialogue()
        try:
            await asyncio.wait_for(stop.wait(), timeout=3600)
        except TimeoutError:
            continue


async def maintain_engines(bot: Bot, stop: asyncio.Event) -> None:
    while not stop.is_set():
        await bot.engines.maintain()
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
        except TimeoutError:
            continue


async def serve(settings: Settings, channel: str, demo: bool, verify: bool, alias: str) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    if channel in {"ilink", "both"}:
        ilink_directory = private_dir(settings.data_dir / "ilink")
        cursors = private_dir(settings.data_dir / "ilink-cursors")
        if alias and not ilink.account_file(ilink_directory, alias).is_file():
            raise ValueError("指定的 iLink 账号尚未授权")
        if not any(ilink_directory.glob("*.json")):
            raise ValueError("无 iLink 凭证，请运行 bigfatfish ilink-login <别名> 后扫码")
    if channel in {"wecom", "both"}:
        wecom.wecom_config(settings)
    if demo:
        key = Message(
            channel="console",
            account="local",
            sender="operator",
            message_id="demo",
            text="",
            reply=probe,
        ).user
        settings = settings.model_copy(
            update={"admin_ids": {key}, "data_dir": private_dir(settings.data_dir / "demo")}
        )

    async with (
        httpx.AsyncClient(follow_redirects=False) as http,
        Store.open(":memory:" if verify else settings.data_dir / "bot.sqlite3") as store,
    ):
        bot = None
        if verify:
            callback = probe
        else:
            model = DemoModel() if demo else build_model(settings, http)
            if not demo:
                if model.requires_cost_limit and not settings.global_daily_cost_micros:
                    raise ValueError("启用该模型配置前须设置已批准的每日金额上限")
                if (settings.global_daily_cost_micros or settings.sillytavern_url) and not (
                    model.rates.input and model.rates.output
                ):
                    raise ValueError("当前模型须配置输入与输出单价")
            bot = Bot(settings, store, model)
            if not demo:
                bot.agent.native_model = native_search_model(settings, http)
            await bot.load_engine_profiles()
            callback = bot.handle
        dispatcher = Dispatcher(callback, settings.queue_size, settings.merge_seconds)

        if verify:
            print(
                "微信连通性验证已启动。在渠道私聊中发送 /ping，收到 pong 后按 Ctrl+C。", flush=True
            )
        log.info("service_started", extra={"channel": channel})
        try:
            async with asyncio.TaskGroup() as group:
                tasks = []
                if not verify:
                    tasks.append(group.create_task(maintain_quality(store, stop)))
                    if bot and bot.engines.probe:
                        tasks.append(group.create_task(maintain_engines(bot, stop)))
                if channel in {"ilink", "both"}:
                    tasks.append(
                        group.create_task(
                            ilink.supervise_accounts(
                                ilink_directory,
                                cursors,
                                dispatcher,
                                stop,
                                alias=alias,
                            )
                        )
                    )
                if channel in {"wecom", "both"}:
                    tasks.append(group.create_task(wecom.run(settings, dispatcher, stop)))
                if channel == "console":
                    await console(dispatcher, stop)
                    stop.set()
                await stop.wait()
                _, unfinished = await asyncio.wait(tasks, timeout=50) if tasks else (set(), set())
                for task in unfinished:
                    task.cancel()
        finally:
            try:
                await dispatcher.close(timeout=20)
            finally:
                if bot:
                    await bot.engines.close()
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.remove_signal_handler(sig)
            log.info("service_stopped", extra={"channel": channel})


async def persona_debug(args) -> None:
    from .persona.dialogue import state_instruction
    from .persona.prompt import PromptBuilder
    from .persona.registry import MAX_CONFIG_BYTES, load_persona
    from .persona.state import PersonaState
    from .persona.style import style_instruction

    with args.config.open("rb") as source:
        persona = load_persona(source.read(MAX_CONFIG_BYTES + 1), "调试配置")
    if persona.finite_view:
        raise ValueError("有限视角配置须在验证过剧情库的隔离运行环境测试")
    now = int(time.time())
    rules = persona.selected_state_mode == "rules"
    instruction = state_instruction(persona) if rules else ""
    style = "" if persona.roleplay else style_instruction(persona.reply_style, args.sample, [])
    state = (
        PersonaState().advance(persona, args.sample, now).prompt_data(persona, now) if rules else {}
    )
    prompt = PromptBuilder(args.context_chars).assemble(
        persona,
        args.sample,
        [],
        ("", ""),
        state,
        instruction="\n".join(part for part in (instruction, style) if part),
    )
    report = prompt.report()
    report["state_mode"] = persona.selected_state_mode
    if args.live:
        settings = Settings()
        async with (
            httpx.AsyncClient(follow_redirects=False) as http,
            Store.open(":memory:") as store,
        ):
            try:
                result = await ModelBudget(store, build_model(settings, http), settings).complete(
                    "synthetic-debug", prompt.messages, max_tokens=260, json_mode=bool(instruction)
                )
            except BudgetExceeded:
                raise ValueError("调试请求超过当前预算") from None
        report["provider_input_tokens"] = result.prompt_tokens
        report["provider_output_tokens"] = result.completion_tokens
    print(json.dumps(report, ensure_ascii=False, indent=2))


async def persona_evaluate(args) -> None:
    from .persona.evaluation import evaluate, read_inputs, write_report

    persona, suite, recorded = read_inputs(args.config, args.suite, args.replies)
    if persona.finite_view:
        raise ValueError("有限视角配置须在验证过剧情库的隔离运行环境测试")
    settings = Settings() if args.live or args.judge else Settings(_env_file=None)
    async with httpx.AsyncClient(follow_redirects=False) as http:
        model = build_model(settings, http) if args.live or args.judge else None
        report = await evaluate(
            suite,
            persona,
            settings,
            model=model if args.live else None,
            judge=model if args.judge else None,
            recorded=recorded,
            limit=args.limit,
        )
    write_report(args.output, report)


async def model_probe(settings: Settings, max_cost_micros: int | None = None) -> None:
    if max_cost_micros is None or not 1 <= max_cost_micros <= 1_000_000:
        raise ValueError("真实模型探测须显式提供已批准的 --max-cost-micros（1 至 1000000 微美元）")
    settings = Settings.model_validate(
        settings.model_dump()
        | {"global_daily_cost_micros": max_cost_micros, "global_daily_requests": 1}
    )
    async with (
        httpx.AsyncClient(follow_redirects=False, trust_env=False) as http,
        Store.open(":memory:") as store,
    ):
        model = build_model(settings, http)
        if model.capabilities.model_catalog and not any(
            entry.accepts_chat is not False and model.name in (entry.model_id, *entry.aliases)
            for entry in await model.catalog()
        ):
            raise ValueError("账户模型目录未确认所配置模型")
        messages = [
            {"role": "user", "content": "合成连通性测试。代号 BLUE。"},
            {"role": "assistant", "content": "已记录。"},
            {"role": "user", "content": "请仅回复刚才的代号。"},
        ]
        try:
            result = await ModelBudget(store, model, settings).complete(
                "model-probe",
                messages,
                max_tokens=32,
            )
        except BudgetExceeded:
            raise ValueError("探测请求超过当前预算") from None
        if result.text.strip().casefold() != "blue":
            raise ValueError("模型返回正文，但未通过合成历史代号检查")
    print(
        f"{model.profile_id} 调用成功。配置 {model.name}，实际 {result.model_version or 'unknown'}，"
        f"输入 {result.prompt_tokens}，输出 {result.completion_tokens}，估算 {result.estimated_micros} 微美元。"
    )


def main() -> int:
    os.umask(0o077)
    root_logger = logging.getLogger()
    handler = logging.StreamHandler()
    handler.setFormatter(JSONLog())
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)
    for logger_name in ("openai", "httpx", "httpcore", "openilink", "aiohttp"):
        logging.getLogger(logger_name).setLevel(logging.CRITICAL)

    parser = argparse.ArgumentParser(prog="bigfatfish")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--channel", choices=["console", "ilink", "wecom", "both"], default="ilink")
    run.add_argument("--demo", action="store_true", help="仅在本地终端使用离线演练模型")
    verify = commands.add_parser("wechat-probe")
    verify.add_argument("--channel", choices=["ilink", "wecom"], default="ilink")
    verify.add_argument("--alias", default="")
    login = commands.add_parser("ilink-login")
    login.add_argument("alias")
    login.add_argument(
        "--other-owner", action="store_true", help="先由运营者实名授权，再由好友扫码"
    )
    login.add_argument("--require-pin", action="store_true", help="请求微信在绑定时要求手机验证码")
    commands.add_parser("init-db")
    admin_password = commands.add_parser("admin-password", help="初始化或修改本机管理台密码")
    admin_password.add_argument("--auth-file", type=Path, required=True)
    admin_password.add_argument("--username")
    model_check = commands.add_parser("model-probe")
    model_check.add_argument("--env-file", type=Path)
    model_check.add_argument("--max-cost-micros", type=int)
    evidence = commands.add_parser("plot-evidence", help="本地记录经作者核实的剧情证据")
    evidence.add_argument("user")
    evidence.add_argument("persona")
    evidence.add_argument("clue")
    saved = commands.add_parser("backup")
    saved.add_argument("destination", type=Path)
    imported = commands.add_parser("persona-import", help="只读导入原创角色工作簿")
    imported.add_argument("workbook", type=Path)
    imported.add_argument("--output", type=Path)
    imported.add_argument("--report", type=Path)
    imported.add_argument("--previous", type=Path)
    compiled = commands.add_parser("persona-compile", help="生成待审的人格草稿")
    compiled.add_argument("workbook", type=Path)
    compiled.add_argument("--draft", required=True, type=Path)
    compiled.add_argument("--previous", type=Path)
    reviewed = commands.add_parser("persona-review", help="审核后导出可加载的角色配置")
    reviewed.add_argument("draft", type=Path)
    reviewed.add_argument("--output", required=True, type=Path)
    reviewed.add_argument("--approve", action="store_true")
    reviewed.add_argument("--accept", action="append", default=[])
    debug = commands.add_parser("persona-debug", help="查看合成提示字段及用量")
    debug.add_argument("config", type=Path)
    debug.add_argument("--sample", required=True, help="使用你编写的虚构测试话题")
    debug.add_argument(
        "--context-chars",
        type=int,
        choices=range(1000, 100001),
        default=18000,
        metavar="1000–100000",
    )
    debug.add_argument(
        "--live", action="store_true", help="发送该测试内容到配置的模型供应商，获取实际用量"
    )
    assessment = commands.add_parser("persona-eval", help="按作者用例评估测试人格")
    assessment.add_argument("config", type=Path)
    assessment.add_argument("suite", type=Path)
    assessment.add_argument("--output", type=Path, required=True)
    mode = assessment.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--replies", type=Path)
    assessment.add_argument("--judge", action="store_true")
    assessment.add_argument("--limit", type=int, choices=range(1, 31), default=12, metavar="1–30")
    quality_export = commands.add_parser("quality-export")
    quality_export.add_argument("database", type=Path)
    quality_export.add_argument("scope")
    quality_export.add_argument("output", type=Path)
    quality_export.add_argument("--include-text", action="store_true")
    quality_analysis = commands.add_parser("quality-analyze")
    quality_analysis.add_argument("source", type=Path)
    quality_analysis.add_argument("output", type=Path)
    args = parser.parse_args()
    phase = args.command

    async def init_db(path: Path) -> None:
        async with Store.open(path):
            print("数据库初始化成功。")

    try:
        if args.command == "admin-password":
            print(f"已设置 {set_password(args.auth_file, args.username)}；重启 Core 后生效")
            return 0
        if args.command == "quality-export":
            from .quality import export

            export(args.database, args.scope, args.output, include_text=args.include_text)
            return 0
        if args.command == "quality-analyze":
            from .quality import analyze

            analyze(args.source, args.output)
            return 0
        if phase == "persona-eval":
            asyncio.run(persona_evaluate(args))
            return 0
        if phase == "persona-debug":
            asyncio.run(persona_debug(args))
            return 0
        if phase in {"persona-compile", "persona-review"}:
            from .persona.compiler import compile_command, review_command

            if phase == "persona-compile":
                return compile_command(args.workbook, args.draft, args.previous)
            return review_command(args.draft, args.output, args.accept, args.approve)
        if phase == "persona-import":
            from .persona.workbook import import_command

            return import_command(args.workbook, args.output, args.report, args.previous)
        if Path(".env").is_file() and (
            Path(".env").is_symlink() or Path(".env").stat().st_mode & 0o077
        ):
            raise ValueError(".env 必须是权限为 0600 的普通文件")
        if phase == "model-probe":
            if args.env_file:
                read_private(args.env_file, limit=0)
            settings = Settings(_env_file=args.env_file) if args.env_file else Settings()
            asyncio.run(model_probe(settings, args.max_cost_micros))
            return 0
        settings = Settings()
        data = private_dir(settings.data_dir)
        if phase == "plot-evidence":
            from .persona.plot import Plot
            from .persona.registry import PersonaRegistry

            registry = PersonaRegistry(
                settings.persona_dir, settings.persona, include_tests=settings.persona_test_mode
            )
            persona = registry.get(args.persona)
            path = data / "bot.sqlite3"
            if not persona or not path.is_file():
                raise ValueError("请检查本地数据库及角色配置")

            async def grant():
                async with Store.open(path) as store:
                    return await Plot(store, settings.plot_dir, settings.persona_dir).grant(
                        args.user, persona, args.clue, admin=args.user in settings.admin_ids
                    )

            if not asyncio.run(grant()):
                raise ValueError("证据未记录，请核实用户审批、存储同意及线索配置")
            print("已记录该用户和人格的经核实线索。")
            return 0
        if phase == "backup":
            backup(data / "bot.sqlite3", args.destination)
            print(f"备份已创建 {args.destination}")
            return 0
        if phase == "ilink-login":
            ilink.login(
                private_dir(data / "ilink"),
                args.alias,
                other_owner=args.other_owner,
                require_pin=args.require_pin,
            )
            print(f"已保存账号 {args.alias} 的授权凭证。")
            return 0
        with instance_lock(data):
            if phase == "init-db":
                asyncio.run(init_db(data / "bot.sqlite3"))
            elif phase == "run":
                if args.demo and args.channel != "console":
                    raise ValueError("--demo 只能与 console 渠道一起使用")
                asyncio.run(serve(settings, args.channel, args.demo, False, ""))
            elif phase == "wechat-probe":
                asyncio.run(serve(settings, args.channel, False, True, args.alias))
    except ValidationError as error:
        keys = ", ".join(str(item["loc"][0]) for item in error.errors() if item["loc"])
        print(f"配置字段无效 {keys}", file=sys.stderr)
        return 1
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, ModelUnavailable, httpx.HTTPError, ExceptionGroup) as error:
        log.error("operation_failed", extra={"error_type": type(error).__name__})
        if isinstance(error, ExceptionGroup):
            for problem in error.exceptions:
                log.error("worker_failed", extra={"error_type": type(problem).__name__})
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
