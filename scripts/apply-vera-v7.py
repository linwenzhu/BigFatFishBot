"""Stage an approved VERA role on the active macOS Core and reload it."""

import argparse
import json
import os
import plistlib
from pathlib import Path

import httpx
from dotenv import dotenv_values

from bigfatfish.files import atomic_write, private_dir, read_private
from bigfatfish.persona.registry import load_persona
from bigfatfish.unified.channel import require_loopback

ROLE = "shen_jianwei"
NAME = f"{ROLE}.json"
LABEL = "com.bigfatfishbot.v2.candidate.core"
REPO = Path(__file__).resolve().parents[1]
CARDS = REPO / "characters/vera"
RELEASES = {
    6: CARDS / "versions/v6",
    7: CARDS / "versions/v7",
    8: CARDS / "versions/v8",
    9: CARDS / "versions/v9",
    10: CARDS / "versions/v10",
    11: CARDS,
}


def deployment():
    plist = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    launch = plistlib.loads(plist.read_bytes())
    _, _, flag, config, action, service = launch["ProgramArguments"]
    if (launch["Label"], flag, action, service) != (LABEL, "--config", "run", "core"):
        raise ValueError("无法识别当前 Core 的启动配置")
    manifest = Path(config)
    settings = json.loads(read_private(manifest))
    origin = require_loopback(settings["core_url"], "http").rstrip("/")
    env = manifest.parent / "core.env"
    read_private(env, limit=0)
    return origin, dotenv_values(env)


def version(client):
    response = client.get("personas")
    response.raise_for_status()
    (role,) = (item for item in response.json() if item["id"] == ROLE)
    return role["version"]


def operate(client, action):
    response = client.post("confirmation", json=action)
    response.raise_for_status()
    response = client.post(
        "operations", json=action | {"confirmation": response.json()["confirmation"]}
    )
    response.raise_for_status()
    if response.json().get("ok") is not True:
        raise ValueError("Core 未确认人格操作")


def checked_release(card, releases):
    payload = json.loads(card)
    number = payload["version"]
    if number not in releases or payload != json.loads(releases[number]):
        raise ValueError("生产角色已变化，请先核对配置")
    return number


def archive_previous(directory, number, releases, staged=None):
    archive_dir = private_dir(private_dir(directory / "versions") / f"v{number}")
    archive = archive_dir / NAME
    if archive.exists():
        original = read_private(archive)
    elif staged is not None:
        original = staged
        atomic_write(archive, original)
    else:
        raise ValueError(f"请先找回 v{number} 归档文件")
    if checked_release(original, releases) != number:
        raise ValueError(f"v{number} 归档与已审核版本不匹配")
    return original


def apply(client, active, target, releases):
    running = version(client)
    staged = read_private(active)
    disk = checked_release(staged, releases)
    if running == target and disk == target:
        return
    if running not in releases or running > target or disk > target:
        raise ValueError("运行角色版本不在本次发布范围")
    candidate = releases[target]
    if disk < target:
        previous = archive_previous(active.parent, disk, releases, staged)
    elif running < target:
        previous = archive_previous(active.parent, running, releases)
    if read_private(active) != staged:
        raise ValueError("角色配置刚被更新，请重新核对")
    if disk < target:
        atomic_write(active, candidate)
    try:
        operate(client, {"action": "reload", "persona": ROLE})
        if version(client) != target:
            raise ValueError(f"管理 API 未显示 v{target}")
    except (httpx.HTTPError, ValueError):
        if checked_release(read_private(active), releases) == target:
            try:
                observed = version(client)
            except (httpx.HTTPError, ValueError):
                raise ValueError("候选文件已暂存，管理 API 状态需要复核，可重试发布") from None
            if observed == target:
                return
            if observed == running:
                atomic_write(active, previous)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=int, choices=(7, 8, 9, 10, 11), default=7)
    parser.add_argument("--apply", action="store_true", help="将角色文件暂存并热加载")
    args = parser.parse_args()
    origin, env = deployment()
    directory = Path(env["PERSONA_DIR"])
    if not directory.is_absolute() or directory.is_symlink():
        raise ValueError("生产角色目录无效")
    active = directory / NAME
    releases = {number: (path / NAME).read_text() for number, path in RELEASES.items()}
    candidate = load_persona(releases[args.target].encode(), NAME)
    if candidate.id != ROLE or candidate.version != args.target:
        raise ValueError("候选角色或版本不匹配")
    disk = checked_release(read_private(active), releases)
    if disk > args.target:
        raise ValueError("当前磁盘上的角色版本更高，请使用管理台回滚")
    if not args.apply:
        print(f"当前角色文件为 v{disk}，VERA v{args.target} 已通过配置校验。")
        return
    if not os.access(directory, os.W_OK):
        raise ValueError("当前会话没有生产角色目录写权限")
    with httpx.Client(
        base_url=origin + "/v2/admin/",
        headers={"Origin": origin},
        trust_env=False,
        timeout=10,
    ) as client:
        login = client.post("login", json={"credential": env["BFF_V2_ADMIN_KEY"]})
        login.raise_for_status()
        client.headers["X-CSRF-Token"] = login.json()["csrf"]
        apply(client, active, args.target, releases)
    print(f"VERA v{args.target} 已热加载，管理 API 确认版本为 v{args.target}。")


if __name__ == "__main__":
    try:
        main()
    except (httpx.HTTPError, OSError) as error:
        raise SystemExit(f"VERA 发布未完成（{type(error).__name__}）") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None
