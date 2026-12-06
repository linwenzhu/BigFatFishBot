#!/bin/sh
# Build a read-only D16 candidate artifact from an exact Git commit.
# Tooling lives outside the frozen app; the app is a clean `git archive` plus
# locked Python and web dependency installs.
set -eu
umask 077
if [ "$#" -ne 2 ]; then
  printf 'Usage: %s <git-sha> <target-root>\n' "$0" >&2
  exit 2
fi
sha=$1
root=$2
case "$root" in
  /*) : ;;
  *) printf 'target-root must be absolute\n' >&2; exit 2 ;;
esac
repo=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo"
if ! git merge-base --is-ancestor "$sha" HEAD; then
  printf 'requested sha is not an ancestor of HEAD\n' >&2
  exit 2
fi
app="$root/app"
if [ -e "$root" ]; then
  printf 'target already exists: %s\n' "$root" >&2
  exit 2
fi
mkdir -p "$app"
git archive "$sha" | tar -x -C "$app"
# Acceptance/ops tooling must never freeze into the app artifact; it is loaded
# from the fixed Git tool SHA instead.
rm -f "$app"/scripts/d16_*.py "$app"/scripts/d16_*.sh "$app"/scripts/w4_history_import.py
rm -rf "$app"/scripts/__pycache__
cd "$app"
uv sync --locked --no-dev --extra sillytavern
npm --prefix web ci
npm --prefix web run build
npm --prefix runtimes/pi ci
find . -type f ! -name MANIFEST.sha256 ! -name ARTIFACT.json ! -path './.venv/*' ! -path './web/node_modules/*' ! -path './runtimes/pi/node_modules/*' -print0 \
  | sort -z | xargs -0 shasum -a 256 > MANIFEST.sha256
printf '{"git_sha":"%s","manifest":"MANIFEST.sha256","built_at":%s}\n' "$sha" "$(date +%s)" > ARTIFACT.json
chmod -R a-w "$root"
printf 'CANDIDATE_READY %s\n' "$root"
