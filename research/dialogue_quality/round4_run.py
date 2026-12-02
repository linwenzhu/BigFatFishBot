"""Run the explicitly approved round-four Flash comparisons using three sealed wallets."""

import argparse
import asyncio
import os
import secrets
import socket
import sys
from pathlib import Path
from shutil import copyfile

from dotenv import dotenv_values

from .cases import long_cases
from .study_budget import Registry, plan

COHORTS = ("holdout", "long-fixed", "long-screen")


def loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def wait_gateway(port: int) -> None:
    async with asyncio.timeout(15):
        while True:
            try:
                _, connection = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                await asyncio.sleep(0.1)
                continue
            connection.close()
            await connection.wait_closed()
            return


async def capture(args, relay: str, env: dict, dest: Path, cohort: str, engine: str) -> None:
    st = ["--sillytavern-url", args.sillytavern_url, "--chromium", str(args.chromium)]
    base = [
        sys.executable,
        "-m",
        "research.dialogue_quality.run",
        "capture",
        "--relay",
        relay,
        *(st if engine == "sillytavern" else []),
    ]
    if cohort == "holdout":
        jobs = [(engine, ["--set", "holdout"])]
    else:
        jobs = [
            (
                f"{engine}-{group}",
                ["--long", group] + (["--rolling"] if cohort == "long-screen" else []),
            )
            for group, _ in long_cases(fixed=True)
        ]
    for stem, selection in jobs:
        out = dest / (stem + ".json")
        if out.exists():
            raise FileExistsError(out)
        with (dest / (stem + ".log")).open("x") as log:
            child = await asyncio.create_subprocess_exec(
                *base,
                *selection,
                "--output",
                str(out),
                stdout=log,
                stderr=log,
                env=env,
            )
            try:
                if await child.wait() != 0:
                    raise RuntimeError(f"Experiment subprocess failed. See {stem}.log")
            finally:
                if child.returncode is None:
                    child.terminate()
                    await child.wait()
        print(f"{cohort}: {stem} captured", flush=True)


async def study(args, cohort: str, env: dict, study_id: str, engines) -> None:
    directory = args.output / cohort
    directory.mkdir(mode=0o700)
    if args.legacy_from:
        source = args.legacy_from / cohort
        for file in source.glob("legacy*.json"):
            copyfile(file, directory / file.name)
    port = loopback_port()
    relay = f"http://127.0.0.1:{port}"
    gateway_env = env | {"BFF_D11_LAB_TOKEN": secrets.token_hex(32)}
    client_env = dict(gateway_env)
    client_env.pop("BFF_D11_EXPERIMENT_API_KEY")
    with (directory / "gateway.log").open("x") as log:
        gateway = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "research.dialogue_quality.experiment",
            "--approved-live",
            "--study-id",
            study_id,
            "--port",
            str(port),
            env=gateway_env,
            stdout=log,
            stderr=log,
        )
        try:
            await wait_gateway(port)
            async with asyncio.TaskGroup() as group:
                for engine in engines:
                    group.create_task(capture(args, relay, client_env, directory, cohort, engine))
        finally:
            if gateway.returncode is None:
                gateway.terminate()
                await gateway.wait()


async def compare(args, env) -> None:
    registry = Registry()
    corrected = args.legacy_from is not None
    suffix = "-corrected" if corrected else ""
    expected = [plan(cohort + suffix, "sillytavern") for cohort in COHORTS]
    authorized_total = (232_320, 44) if corrected else (644_160, 132)
    if (
        sum(item.peak_micros for item in expected),
        sum(item.attempts for item in expected),
    ) != authorized_total:
        raise ValueError("Frozen matrix changed. Independent approval is required.")
    if corrected:
        # Keep the original Legacy transcript and preserve all original wallets.
        for cohort in COHORTS:
            if not list((args.legacy_from / cohort).glob("legacy*.json")):
                raise ValueError("Original Legacy evidence is required for every cohort")
    args.output.mkdir(mode=0o700)
    for item in expected:
        registry.authorize(item, item.peak_micros, args.approval_ref)
    async with asyncio.TaskGroup() as group:
        for item in expected:
            group.create_task(
                study(
                    args,
                    item.kind.removesuffix(suffix) if suffix else item.kind,
                    env,
                    item.id,
                    item.engines,
                )
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--key-env", type=Path, required=True)
    parser.add_argument("--approval-ref", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--chromium", type=Path, required=True)
    parser.add_argument("--sillytavern-url", required=True)
    parser.add_argument(
        "--legacy-from", type=Path, help="Rerun SillyTavern only with separately approved wallets"
    )
    args = parser.parse_args()
    os.umask(0o077)
    api_key = dotenv_values(args.key_env, interpolate=False).get("DEEPSEEK_API_KEY")
    if not api_key:
        parser.error("Experiment model key is unavailable")
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TMPDIR") if key in os.environ}
    env["BFF_D11_EXPERIMENT_API_KEY"] = api_key
    asyncio.run(compare(args, env))


if __name__ == "__main__":
    main()
