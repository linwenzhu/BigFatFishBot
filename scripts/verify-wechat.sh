#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
exec uv run --locked bigfatfish wechat-probe "$@"
