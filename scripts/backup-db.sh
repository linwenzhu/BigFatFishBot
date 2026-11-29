#!/usr/bin/env bash
set -euo pipefail
umask 077
if [ "$#" -gt 1 ]; then
  printf '用法 %s [备份文件路径]\n' "$0" >&2
  exit 2
fi
destination="${1:-}"
case "$destination" in
  /*|'') ;;
  *) destination="$PWD/$destination" ;;
esac
cd "$(dirname "$0")/.."
if [ -z "$destination" ]; then
  destination="$PWD/backups/bot-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"
fi
exec uv run --locked bigfatfish backup "$destination"
