#!/usr/bin/env bash
set -euo pipefail
umask 077

if [ "$#" -ne 3 ]; then
  printf 'Usage: %s /absolute/pinned/upstream /absolute/isolated-data port\n' "$0" >&2
  exit 2
fi
pinned=82b64a45c34facbc98ff4b9f33c067d3ccab6a17
upstream=$(cd "$1" && pwd -P)
case "$2" in
  /*) ;;
  *) printf 'The isolated data path must be absolute.\n' >&2; exit 2 ;;
esac
if [ "$(git -C "$upstream" rev-parse HEAD)" != "$pinned" ] ||
   [ -n "$(git -C "$upstream" status --porcelain --untracked-files=no)" ] ||
   [ ! -d "$upstream/node_modules" ]; then
  printf 'Use the clean pinned SillyTavern worktree with npm ci dependencies.\n' >&2
  exit 2
fi
mkdir -p "$2"
data=$(cd "$2" && pwd -P)
marker="$data/.bigfatfish-sillytavern"
if [ ! -f "$marker" ]; then
  if [ -n "$(find "$data" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    printf 'A new dedicated empty SillyTavern data directory is required.\n' >&2
    exit 2
  fi
  printf '%s\n' "$pinned" > "$marker"
fi
[ "$(cat "$marker")" = "$pinned" ]
chmod 700 "$data"
printf '%s\n' 'listen: false' 'protocol:' '  ipv4: true' '  ipv6: false' \
  'enableExtensions: false' 'autorun: false' 'enableUserAccounts: false' \
  'enableCorsProxy: false' > "$data/bigfatfish-runtime.yaml"
cd "$upstream"
exec env -i PATH="$PATH" HOME="$data" NODE_ENV=production node server.js --listen false \
  --dataRoot "$data" --configPath "$data/bigfatfish-runtime.yaml" --port "$3"
