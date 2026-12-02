"""Render and operate candidate V2 services without consulting any legacy deployment."""

import argparse
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

import httpx
from dotenv import dotenv_values

from bigfatfish.files import backup_database, read_private
from bigfatfish.unified.channel import require_loopback


def launchctl(*args):
    return subprocess.run(["launchctl", *args], check=False).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument(
        "action",
        choices=("render", "run", "start", "stop", "restart", "status", "logs", "health", "backup"),
    )
    parser.add_argument("service", choices=("core", "qq", "ilink", "llbot"))
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    path = args.config.resolve()
    config = json.loads(read_private(path, limit=32768))
    root = path.parent
    service = args.service
    if service == "llbot":
        if args.action not in {"start", "stop", "restart", "status", "health"}:
            parser.error("LLBot 使用独立 Docker 容器，应用日志仅由其独立管理")
        container = "bff-qq-v2-llbot-trial"
        if args.action in {"start", "stop", "restart"}:
            return subprocess.run(["docker", args.action, container], check=False).returncode
        return subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Status}}", container], check=False
        ).returncode

    label = f"com.bigfatfishbot.v2.candidate.{service}"
    domain = f"gui/{os.getuid()}"
    plist = root / f"{service}.plist"
    logfile = root / f"{service}.log"
    core_url = require_loopback(config["core_url"], "http")
    data = root / service
    if args.action == "render":
        payload = {
            "Label": label,
            "ProgramArguments": [
                sys.executable,
                str(Path(__file__).resolve()),
                "--config",
                str(path),
                "run",
                service,
            ],
            "WorkingDirectory": str(root),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "ThrottleInterval": 10,
            "ExitTimeOut": 90 if service == "ilink" else 60,
            "Umask": 0o077,
            "StandardOutPath": str(logfile),
            "StandardErrorPath": str(logfile),
        }
        fd = os.open(plist, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            plistlib.dump(payload, stream)
        print(plist)
        return 0
    if args.action == "run":
        env_file = root / f"{service}.env"
        read_private(env_file, limit=0)
        config_env = dotenv_values(env_file)
        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"HOME", "PATH", "LANG", "TMPDIR"}
        }
        allowed = {
            "core": ("ILINK_TOKEN", "QQ_TOKEN", "ADMIN_KEY"),
            "qq": ("QQ_TOKEN", "ONEBOT_TOKEN"),
            "ilink": ("ILINK_TOKEN",),
        }
        for key in allowed[service]:
            name = f"BFF_V2_{key}"
            if config_env.get(name):
                env[name] = config_env[name]
        launch = [sys.executable, "-m", "bigfatfish.unified.cli"]
        if service == "core":
            url = httpx.URL(core_url)
            launch.extend(
                [
                    "core",
                    "--env-file",
                    str(env_file),
                    "--host",
                    url.host,
                    "--port",
                    str(url.port),
                ]
            )
            if config.get("dual_config"):
                launch.extend(["--dual-config", str(config["dual_config"])])
            else:
                launch.extend(["--data-dir", str(data)])
            if config.get("admin_dist"):
                launch.extend(["--admin-dist", config["admin_dist"]])
        else:
            launch.extend(["channel", service, "--data-dir", str(data), "--core-url", core_url])
            if config.get("release"):
                launch.extend(["--release", str(config["release"])])
            if service == "ilink" and config.get("ilink_state_root"):
                launch.extend(["--ilink-state-root", str(config["ilink_state_root"])])
            if service == "qq":
                launch.extend(
                    [
                        "--bot-id",
                        str(int(config["qq_bot_id"])),
                        "--onebot-url",
                        require_loopback(config["onebot_url"], "ws"),
                    ]
                )
        os.execve(sys.executable, launch, env)
    if args.action == "start":
        return launchctl("bootstrap", domain, str(plist))
    if args.action == "stop":
        return launchctl("bootout", f"{domain}/{label}")
    if args.action == "restart":
        return launchctl("kickstart", "-k", f"{domain}/{label}")
    if args.action == "status":
        result = subprocess.run(["launchctl", "print", f"{domain}/{label}"], capture_output=True)
        print(f"{service}: {'registered' if result.returncode == 0 else 'stopped'}")
        return result.returncode
    if args.action == "logs":
        for line in read_private(logfile, limit=1_000_000).splitlines()[-80:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            event = row.get("event")
            if isinstance(event, str) and event.isascii() and event.replace("_", "").isalnum():
                print(row.get("time", ""), event)
        return 0
    if args.action == "backup":
        if service != "core" or not args.backup or read_private(data / ".bigfatfish-v2") != "core":
            parser.error("备份要求独立 V2 Core 及新目标文件")
        backup_database(data / "bot.sqlite3", args.backup)
        return 0
    try:
        with httpx.Client(trust_env=False, timeout=3) as http:
            if service == "core":
                response = http.get(core_url + "/health")
                print("core", response.status_code)
                return int(not response.is_success)
            env_file = root / f"{service}.env"
            read_private(env_file, limit=0)
            token = dotenv_values(env_file).get(f"BFF_V2_{service.upper()}_TOKEN", "")
            response = http.get(
                core_url + "/v2/channel/health", headers={"Authorization": f"Bearer {token}"}
            )
    except (OSError, httpx.HTTPError, ValueError):
        print(service, "unavailable")
        return 1
    online = response.is_success and response.json().get("online") is True
    print(service, "online" if online else "unavailable")
    return int(not online)


if __name__ == "__main__":
    raise SystemExit(main())
