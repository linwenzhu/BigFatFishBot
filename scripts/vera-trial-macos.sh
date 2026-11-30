#!/usr/bin/env bash
set -euo pipefail
umask 077

repo="$(cd "$(dirname "$0")/.." && pwd -P)"
: "${VERA_HOME:?Set VERA_HOME to the private VERA trial bundle.}"
home="$(cd "$VERA_HOME" && pwd -P)"
if [[ ! -f "$home/roles/shen_jianwei.json" || ! -f "$home/plot/shen_jianwei.json" ]]; then
    printf '%s\n' 'The trial bundle needs roles/shen_jianwei.json and plot/shen_jianwei.json.' >&2
    exit 1
fi
if [[ ! -x "$repo/.venv/bin/bigfatfish" ]]; then
    printf '%s\n' 'Run uv sync --locked in the trial worktree first.' >&2
    exit 1
fi
for folder in "$home/run" "$home/run/wechat" "$home/run/console"; do
    if [[ -L "$folder" ]]; then
        printf '%s\n' 'The trial data path must use ordinary directories.' >&2
        exit 1
    fi
done

action="${1:-prepare}"
trial="$home/run/wechat"
if [[ "$action" == console ]]; then
    trial="$home/run/console"
fi
mkdir -p "$trial"
cd "$trial"
for file in .env bot.sqlite3 bot.sqlite3-wal bot.sqlite3-shm; do
    if [[ -L "$file" ]]; then
        printf '%s\n' 'The trial database and its environment file must not be symlinks.' >&2
        exit 1
    fi
done
export DATA_DIR="$trial" PERSONA_DIR="$home/roles" PLOT_DIR="$home/plot"

case "$action" in
    prepare)
        if [[ ! -e .env && ! -L .env ]]; then
            (
                set -o noclobber
                printf 'DEEPSEEK_API_KEY=\nADMIN_IDS=[]\n' > .env
            )
        fi
        printf 'Trial directory %s\n' "$trial"
        ;;
    bind)
        shift
        exec "$repo/.venv/bin/bigfatfish" ilink-login "$@"
        ;;
    probe)
        exec "$repo/.venv/bin/bigfatfish" model-probe
        ;;
    run)
        printf 'VERA trial PID %s\n' "$$"
        exec "$repo/.venv/bin/bigfatfish" run --channel ilink
        ;;
    console)
        exec "$repo/.venv/bin/bigfatfish" run --channel console --demo
        ;;
    *)
        printf 'Usage: %s prepare|bind ALIAS [--other-owner] [--require-pin]|probe|run|console\n' "$0" >&2
        exit 2
        ;;
esac
