"""Standalone V2 core and channel process entry point."""

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

import httpx
import uvicorn
from pydantic import ValidationError

from ..channels import ilink, onebot
from ..cli import DemoModel, JSONLog, build_model, instance_lock, maintain_quality
from ..files import atomic_write, private_dir, read_private
from ..settings import Settings
from ..store import Store
from .api import create_app
from .channel import RemoteChannel, require_loopback
from .service import Channel, CoreService

log = logging.getLogger(__name__)
TOKEN_VARS: dict[Channel, str] = {"ilink": "BFF_V2_ILINK_TOKEN", "qq": "BFF_V2_QQ_TOKEN"}


def secret(name: str) -> str:
    return os.environ.get(name, "")


def state_directory(path: Path, purpose: str) -> Path:
    root = private_dir(path.expanduser().absolute())
    marker = root / ".bigfatfish-v2"
    if not marker.exists():
        if any(root.iterdir()):
            raise ValueError("V2 数据目录必须是全新的空目录")
        atomic_write(marker, purpose)
    if read_private(marker, limit=64) != purpose:
        raise ValueError("V2 数据目录类型不匹配")
    return root


async def core(args) -> None:
    root = state_directory(args.data_dir, "core")
    if args.env_file:
        read_private(args.env_file, limit=0)
    settings = Settings(_env_file=args.env_file, data_dir=root)
    tokens = {channel: secret(key) for channel, key in TOKEN_VARS.items() if secret(key)}
    if not tokens:
        raise ValueError("设置 BFF_V2_ILINK_TOKEN 或 BFF_V2_QQ_TOKEN")
    stop = asyncio.Event()
    with instance_lock(root):
        async with (
            httpx.AsyncClient(follow_redirects=False, trust_env=False) as http,
            Store.open(root / "bot.sqlite3") as store,
        ):
            model = DemoModel() if args.demo else build_model(settings, http)
            service = CoreService(settings, store, model)
            await service.bot.load_engine_profiles()
            app = create_app(
                service,
                tokens,
                admin_key=secret("BFF_V2_ADMIN_KEY"),
                admin_dist=args.admin_dist,
            )
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host=args.host,
                    port=args.port,
                    access_log=False,
                    proxy_headers=False,
                    timeout_graceful_shutdown=12,
                )
            )
            maintenance = asyncio.create_task(maintain_quality(store, stop))
            try:
                await server.serve()
            finally:
                stop.set()
                await asyncio.gather(maintenance, return_exceptions=True)
            if not server.started:
                raise ValueError("统一后端未成功监听")


async def adapter(args) -> None:
    url = require_loopback(args.core_url, "http")
    token = secret(TOKEN_VARS[args.channel])
    if not token:
        raise ValueError(f"设置 {TOKEN_VARS[args.channel]}")
    root = state_directory(args.data_dir, args.channel)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        with instance_lock(root):
            async with httpx.AsyncClient(
                base_url=url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=8,
                follow_redirects=False,
                trust_env=False,
            ) as http:
                bridge = RemoteChannel(http, args.channel)
                monitor = asyncio.create_task(bridge.heartbeat())
                try:
                    if args.channel == "ilink":
                        bindings = private_dir(root / "ilink")
                        cursors = private_dir(root / "ilink-cursors")
                        if not any(bindings.glob("*.json")):
                            raise ValueError("先在独立 V2 渠道目录执行 ilink-login")
                        await ilink.supervise_accounts(bindings, cursors, bridge, stop)
                    else:
                        if not args.bot_id:
                            raise ValueError("QQ 渠道需要 --bot-id")
                        locks = private_dir(Path("/tmp") / f"bigfatfish-v2-{os.getuid()}")
                        if locks.stat().st_uid != os.getuid():
                            raise ValueError("无效的 OneBot 进程锁目录")
                        lock = private_dir(locks / str(args.bot_id))
                        with instance_lock(lock):
                            await onebot.run(
                                args.onebot_url,
                                secret("BFF_V2_ONEBOT_TOKEN"),
                                args.bot_id,
                                bridge,
                                stop,
                            )
                finally:
                    monitor.cancel()
                    await asyncio.gather(monitor, return_exceptions=True)
                    await bridge.close()
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def main() -> int:
    parser = argparse.ArgumentParser(prog="bigfatfish-v2")
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("core")
    server.add_argument("--data-dir", type=Path, required=True)
    server.add_argument("--env-file", type=Path)
    server.add_argument("--host", choices=("127.0.0.1", "::1"), default="127.0.0.1")
    server.add_argument("--port", type=int, default=8810)
    server.add_argument("--demo", action="store_true")
    server.add_argument("--admin-dist", type=Path)
    channel = commands.add_parser("channel")
    channel.add_argument("channel", choices=("ilink", "qq"))
    channel.add_argument("--data-dir", type=Path, required=True)
    channel.add_argument("--core-url", default="http://127.0.0.1:8810")
    channel.add_argument("--onebot-url", default="ws://127.0.0.1:33001")
    channel.add_argument("--bot-id", type=int)
    login = commands.add_parser("ilink-login")
    login.add_argument("alias")
    login.add_argument("--data-dir", type=Path, required=True)
    login.add_argument("--other-owner", action="store_true")
    login.add_argument("--require-pin", action="store_true")
    args = parser.parse_args()
    handler = logging.StreamHandler()
    handler.setFormatter(JSONLog())
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    for logger_name in ("httpx", "httpcore", "openai", "aiohttp.access"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    try:
        if args.command == "core":
            if not 1 <= args.port <= 65535:
                raise ValueError("端口必须在 1–65535")
            asyncio.run(core(args))
        elif args.command == "channel":
            asyncio.run(adapter(args))
        else:
            root = state_directory(args.data_dir, "ilink")
            with instance_lock(root):
                ilink.login(
                    private_dir(root / "ilink"),
                    args.alias,
                    other_owner=args.other_owner,
                    require_pin=args.require_pin,
                )
    except (OSError, ValidationError, ValueError, onebot.ProtocolError) as error:
        log.error("v2_operation_failed", extra={"error_type": type(error).__name__})
        if isinstance(error, (ValueError, onebot.ProtocolError)) and not isinstance(
            error, ValidationError
        ):
            print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
