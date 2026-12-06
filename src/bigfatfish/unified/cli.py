"""Standalone V2 core and channel process entry point."""

import argparse
import asyncio
import logging
import os
import signal
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import uvicorn
from pydantic import ValidationError

from ..channels import ilink, onebot
from ..cli import DemoModel, JSONLog, instance_lock, maintain_quality
from ..files import atomic_write, private_dir, read_private
from ..providers.deepseek import native_search_model
from ..settings import Settings
from ..store import Store
from .admin_auth import set_password
from .api import create_app
from .channel import RemoteChannel, require_loopback
from .directory import CoreDirectory, Deployment
from .model_control import ModelControl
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
    deployment = (
        Deployment.model_validate_json(read_private(args.dual_config, limit=16385))
        if args.dual_config
        else None
    )
    root = state_directory(deployment.qq if deployment else args.data_dir, "core")
    if args.env_file:
        read_private(args.env_file, limit=0)
    settings = Settings(_env_file=args.env_file, data_dir=root)
    tokens = {channel: secret(key) for channel, key in TOKEN_VARS.items() if secret(key)}
    if not tokens or (deployment and tokens.keys() != TOKEN_VARS.keys()):
        raise ValueError("设置 BFF_V2_ILINK_TOKEN 或 BFF_V2_QQ_TOKEN")
    stop = asyncio.Event()
    async with AsyncExitStack() as stack:
        stack.enter_context(instance_lock(root))
        http = await stack.enter_async_context(
            httpx.AsyncClient(follow_redirects=False, trust_env=False)
        )
        control = None if args.demo else ModelControl(settings, http)
        model = control.model if control else DemoModel()
        store = await stack.enter_async_context(Store.open(root / "bot.sqlite3"))
        policy = deployment.qq_policy.model_dump(exclude_none=True) if deployment else {}
        primary = CoreService(Settings.model_validate(settings.model_dump() | policy), store, model)
        stores = [store]
        if deployment:
            ilink_root = state_directory(deployment.ilink, "core")
            stack.enter_context(instance_lock(ilink_root))
            ilink_db = ilink_root / "bot.sqlite3"
            if (
                (root / "bot.sqlite3").is_file()
                and ilink_db.is_file()
                and ilink_db.samefile(root / "bot.sqlite3")
            ):
                raise ValueError("两个渠道不能打开同一数据库")
            ilink_store = await stack.enter_async_context(Store.open(ilink_db))
            projection = deployment.ilink_policy.model_dump(exclude_none=True)
            secondary = CoreService(
                Settings.model_validate(
                    settings.model_dump() | projection | {"data_dir": ilink_root}
                ),
                ilink_store,
                model,
                engines=primary.bot.engines,
            )
            directory = CoreDirectory(
                {"qq": primary, "ilink": secondary}, release=deployment.release
            )
            await directory.activate(deployment.limits)
            stores.append(ilink_store)
        else:
            await primary.bot.load_engine_profiles()
            directory = CoreDirectory(primary)
        directory.model_control = control
        if control:
            control.validate_active(directory)
            search_model = native_search_model(settings, http)
            for item in directory.services.values():
                item.bot.model_services = control.services
                item.bot.agent.native_model = search_model
        app = create_app(
            directory,
            tokens,
            admin_key=secret("BFF_V2_ADMIN_KEY"),
            admin_dist=args.admin_dist,
            admin_auth=settings.data_dir / "admin-auth.json",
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
        maintenance = [asyncio.create_task(maintain_quality(item, stop)) for item in stores]
        try:
            await server.serve()
        finally:
            stop.set()
            await asyncio.gather(*maintenance, return_exceptions=True)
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
                bridge = RemoteChannel(http, args.channel, release=args.release)
                monitor = asyncio.create_task(bridge.heartbeat())

                async def graceful_restart():
                    await bridge.restart_requested.wait()
                    stop.set()

                recovery = asyncio.create_task(graceful_restart())
                try:
                    if args.channel == "ilink":
                        data = private_dir(args.ilink_state_root) if args.ilink_state_root else root
                        bindings = private_dir(data / "ilink")
                        cursors = private_dir(data / "ilink-cursors")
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
                    recovery.cancel()
                    await asyncio.gather(monitor, recovery, return_exceptions=True)
                    await bridge.close()
                if bridge.restart_requested.is_set():
                    raise ValueError("已收到受控重连请求，请由服务管理器重新启动适配器")
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def main() -> int:
    parser = argparse.ArgumentParser(prog="bigfatfish-v2")
    commands = parser.add_subparsers(dest="command", required=True)
    server = commands.add_parser("core")
    layout = server.add_mutually_exclusive_group(required=True)
    layout.add_argument("--data-dir", type=Path)
    layout.add_argument("--dual-config", type=Path)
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
    channel.add_argument("--ilink-state-root", type=Path)
    channel.add_argument("--release", default="development")
    login = commands.add_parser("ilink-login")
    login.add_argument("alias")
    login.add_argument("--data-dir", type=Path, required=True)
    login.add_argument("--other-owner", action="store_true")
    login.add_argument("--require-pin", action="store_true")
    password = commands.add_parser("admin-password", help="初始化或修改本机管理台密码")
    password.add_argument("--auth-file", type=Path, required=True)
    password.add_argument("--username")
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
        elif args.command == "admin-password":
            print(f"已设置 {set_password(args.auth_file, args.username)}；重启 Core 后生效")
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
