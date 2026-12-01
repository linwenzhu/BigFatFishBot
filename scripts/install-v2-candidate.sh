#!/bin/sh
# Build a release checkout and render candidate services without starting them.
set -eu
umask 077
if [ "$#" -ne 1 ]; then
  printf 'Usage: %s /absolute/path/to/services.json\n' "$0" >&2
  exit 2
fi
case "$1" in
  /*) config=$1 ;;
  *) printf 'Use an absolute path for services.json\n' >&2; exit 2 ;;
esac
repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo"
uv sync --locked --no-dev
npm --prefix web ci
npm --prefix web run typecheck
npm --prefix web run build
if [ "$(uname -s)" = Darwin ]; then
  for service in core ilink qq; do
    uv run --locked --no-dev python scripts/unified-ops.py --config "$config" render "$service"
  done
else
  printf 'Linux candidate template: %s/deploy/bigfatfishbot-v2@.service\n' "$repo"
fi
