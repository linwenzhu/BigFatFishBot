"""Stage the writing model release, replace the local Core, and verify or roll back."""

import argparse
import asyncio
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import tarfile
from contextlib import closing
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.request import getproxies

import httpx
from dotenv import dotenv_values

from bigfatfish.daily_writing.mistral import (
    MISTRAL_ENDPOINT,
    MISTRAL_MODEL,
    MISTRAL_PROFILE,
    MISTRAL_RATES,
    MISTRAL_RESERVE,
)
from bigfatfish.daily_writing.provider import WritingProvider
from bigfatfish.daily_writing.settings import DailySettings
from bigfatfish.daily_writing.skill import WRITING_VERSION
from bigfatfish.files import atomic_write, backup_database, read_private
from bigfatfish.settings import Settings

LABEL = "com.bigfatfishbot.w4.core"
REPO = Path(__file__).resolve().parents[1]
DEFAULT_HOME = Path.home() / "Library/Application Support/BigFatFishBot-D16"
DEFAULT_MISTRAL_KEY = Path.home() / (
    "Library/Application Support/BigFatFishBot-D14/3614b03/state/aihubmix.key"
)


def command(*args, **kwargs):
    return subprocess.check_output(list(args), text=True, **kwargs).strip()


def prepare_profiles(settings, key_file):
    data = json.loads(read_private(settings.daily_writing_profiles_file))
    data["providers"]["aihubmix-writing"] = {
        "adapter_type": "openai-compatible",
        "display_name": "AIHubMix Mistral Writing",
        "base_url": MISTRAL_ENDPOINT,
        "api_key_file": str(key_file),
        "timeout": 90,
        "proxy": getproxies().get("https"),
    }
    data["profiles"][MISTRAL_PROFILE] = {
        "provider_id": "aihubmix-writing",
        "model_id": MISTRAL_MODEL,
        "capabilities": {"json_mode": True, "reasoning": True},
        "rates": asdict(MISTRAL_RATES),
        "token_field": "max_tokens",
        "reasoning_effort": "low",
        "reasoning_reserve": MISTRAL_RESERVE,
    }
    return data


async def verify_profiles(settings, config, path):
    provider = WritingProvider(settings.model_copy(update={"daily_writing_profiles_file": path}))
    async with provider.open(config) as (primary, _):
        if primary.manual_only or primary.currency != config.currency:
            raise ValueError("默认写作模型配置无效")
    selected = config.model_copy(update={"profile": MISTRAL_PROFILE})
    async with provider.open(selected) as (alternate, _):
        if not alternate.manual_only or alternate.currency != config.currency:
            raise ValueError("Mistral 写作配置无效")


def snapshot(origin, credential):
    with httpx.Client(base_url=origin, trust_env=False, timeout=5) as http:
        response = http.post(
            "/v2/admin/login", headers={"Origin": origin}, json={"credential": credential}
        )
        response.raise_for_status()
        csrf = response.json()["csrf"]
        try:
            result = {}
            for endpoint in ("overview", "models", "runtime", "daily-writing"):
                response = http.get("/v2/admin/" + endpoint)
                response.raise_for_status()
                result[endpoint] = response.json()
            return result
        finally:
            http.post(
                "/v2/admin/logout",
                headers={"Origin": origin, "X-CSRF-Token": csrf},
            )


def stage(old, dual, services, profiles, revision, release, *, keep_profiles=False):
    release.mkdir(mode=0o700)
    app, state, launchd = (release / name for name in ("app", "state", "launchd"))
    for path in (app, state, launchd):
        path.mkdir(mode=0o700)
    archive = subprocess.check_output(["git", "archive", revision], cwd=REPO)
    with tarfile.open(fileobj=BytesIO(archive)) as source:
        source.extractall(app, filter="data")
    web_dist = old / "app/web/dist" if keep_profiles else REPO / "web/dist"
    shutil.copytree(web_dist, app / "web/dist")
    pi_dependencies = old / "app/runtimes/pi/node_modules"
    if keep_profiles and pi_dependencies.is_dir():
        shutil.copytree(pi_dependencies, app / "runtimes/pi/node_modules", symlinks=True)
    subprocess.run(
        ["uv", "sync", "--locked", "--no-dev", "--extra", "sillytavern"], cwd=app, check=True
    )
    profiles_path = state / "daily-writing-profiles.json"
    atomic_write(profiles_path, json.dumps(profiles, ensure_ascii=False))
    source_env = read_private(old / "state/core.env")
    atomic_write(
        state / "core.env",
        "\n".join(
            line
            for line in source_env.splitlines()
            if not line.startswith("DAILY_WRITING_PROFILES_FILE=")
        )
        + "\n"
        + "DAILY_WRITING_PROFILES_FILE="
        + json.dumps(str(profiles_path), ensure_ascii=False)
        + "\n",
    )
    dual_config = state / "dual.json"
    atomic_write(dual_config, json.dumps({**dual, "release": revision}, ensure_ascii=False))
    config = state / "services.json"
    atomic_write(
        config,
        json.dumps(
            {
                **services,
                "dual_config": str(dual_config),
                "release": revision,
                "admin_dist": str(app / "web/dist"),
            },
            ensure_ascii=False,
        ),
    )
    old_plist = old / "launchd" / f"{LABEL}.plist"
    plist = plistlib.loads(read_private(old_plist).encode())
    plist.update(
        ProgramArguments=[
            str(app / ".venv/bin/python"),
            str(app / "scripts/unified-ops.py"),
            "--config",
            str(config),
            "run",
            "core",
        ],
        WorkingDirectory=str(state),
        StandardOutPath=str(state / "core.log"),
        StandardErrorPath=str(state / "core.log"),
    )
    path = launchd / old_plist.name
    atomic_write(path, plistlib.dumps(plist).decode())
    return path


def wait_for_core(origin):
    deadline = monotonic() + 30
    with httpx.Client(base_url=origin, trust_env=False, timeout=2) as http:
        while monotonic() < deadline:
            try:
                if http.get("/health").json().get("status") == "ready":
                    return
            except (httpx.HTTPError, ValueError):
                pass
            sleep(0.5)
    raise RuntimeError("Core 健康检查超时")


def verify_release(before, after, revision):
    writing = after["daily-writing"]
    advertised = {item["profile"]: item for item in writing["profiles"]}
    for name in (before["daily-writing"]["config"]["profile"], MISTRAL_PROFILE):
        if not advertised.get(name, {}).get("verified"):
            raise RuntimeError("写作模型配置验收失败")
    if (
        writing["skill_version"] != WRITING_VERSION
        or writing["config"] != before["daily-writing"]["config"]
        or after["overview"]["release"] != revision
        or after["models"]["active"] != before["models"]["active"]
        or after["runtime"]["active"] != before["runtime"]["active"]
    ):
        raise RuntimeError("部署后 Core、写作配置或聊天 Runtime 不一致")
    for name, channel in before["overview"]["channels"].items():
        if channel["online"] and not after["overview"]["channels"][name]["online"]:
            raise RuntimeError("部署后渠道未恢复在线")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production", type=Path, default=DEFAULT_HOME)
    parser.add_argument("--current", default="547e440a")
    parser.add_argument("--mistral-key-file", type=Path, default=DEFAULT_MISTRAL_KEY)
    parser.add_argument(
        "--keep-profiles",
        action="store_true",
        help="沿用当前写作供应商配置、管理端构建和 Pi 依赖，适用于纯后端写作发布",
    )
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    old = args.production.resolve() / "releases" / args.current
    if old.parent != args.production.resolve() / "releases":
        parser.error("当前 release 必须是 releases 的直接子目录")
    service = f"gui/{os.getuid()}/{LABEL}"
    old_plist = old / "launchd" / f"{LABEL}.plist"
    if f"path = {old_plist}" not in command("launchctl", "print", service):
        raise RuntimeError("实际运行的 Core 与预期 release 不一致")
    services = json.loads(read_private(old / "state/services.json"))
    origin = services["core_url"]
    if httpx.URL(origin).host != "127.0.0.1":
        raise ValueError("Core 必须使用本机地址")
    dual = json.loads(read_private(Path(services["dual_config"])))
    env = old / "state/core.env"
    credential = dotenv_values(env)["BFF_V2_ADMIN_KEY"]
    before = snapshot(origin, credential)
    config = DailySettings.model_validate(before["daily-writing"]["config"])
    settings = Settings(_env_file=env, data_dir=Path(dual["qq"]))
    if args.keep_profiles:
        profiles = json.loads(read_private(settings.daily_writing_profiles_file))
    else:
        profiles = prepare_profiles(settings, args.mistral_key_file.resolve())
    with TemporaryDirectory(prefix="bff-writing-profiles-") as temporary:
        path = Path(temporary) / "profiles.json"
        atomic_write(path, json.dumps(profiles, ensure_ascii=False))
        asyncio.run(verify_profiles(settings, config, path))
    if not args.apply:
        print("生产 Core、双渠道配置及两套写作模型预检通过。")
        return
    if any(channel["backlog"] for channel in before["overview"]["channels"].values()):
        raise RuntimeError("渠道仍有待处理任务")
    for name in ("qq", "ilink"):
        uri = (Path(dual[name]) / "bot.sqlite3").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            pending = connection.execute(
                "SELECT EXISTS(SELECT 1 FROM dw_jobs WHERE status IN ('pending','generating'))"
            ).fetchone()[0]
        if pending:
            raise RuntimeError("写作仍有待处理任务")
    if command("git", "status", "--porcelain", cwd=REPO):
        raise RuntimeError("先提交发布内容，再构建 release")
    revision = command("git", "rev-parse", "HEAD", cwd=REPO)
    if args.keep_profiles and command(
        "git",
        "diff",
        "--name-only",
        args.current,
        revision,
        "--",
        "web",
        "runtimes/pi",
        "uv.lock",
        cwd=REPO,
    ):
        raise RuntimeError("管理端或运行依赖有变更，不能沿用旧版构建")
    release = old.parent / revision[:8]
    new_plist = stage(
        old, dual, services, profiles, revision, release, keep_profiles=args.keep_profiles
    )
    for name in ("qq", "ilink"):
        backup_database(Path(dual[name]) / "bot.sqlite3", release / "backups" / f"{name}.sqlite3")
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", service], check=True)
    try:
        subprocess.run(["launchctl", "bootstrap", domain, str(new_plist)], check=True)
        wait_for_core(origin)
        deadline = monotonic() + 60
        while True:
            try:
                verify_release(before, snapshot(origin, credential), revision)
                break
            except RuntimeError:
                if monotonic() >= deadline:
                    raise
                sleep(12)
    except BaseException:
        subprocess.run(["launchctl", "bootout", service], check=False)
        subprocess.run(["launchctl", "bootstrap", domain, str(old_plist)], check=True)
        wait_for_core(origin)
        raise
    print(f"生产 Core 已上线 {revision}，原在线渠道已恢复，写作模型及聊天 Runtime 校验通过。")


if __name__ == "__main__":
    os.umask(0o077)
    main()
