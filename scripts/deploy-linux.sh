#!/usr/bin/env bash
set -euo pipefail
umask 022
if [ "$(uname -s)" != Linux ] || [ "$(id -u)" -ne 0 ]; then
  printf '请在 Linux 目标服务器用 root 安装。\n' >&2
  exit 2
fi
command -v uv >/dev/null
command -v systemctl >/dev/null
source_dir="$(cd "$(dirname "$0")/.." && pwd)"
install_dir=/opt/bigfatfishbot
config_dir=/etc/bigfatfishbot
state_dir=/var/lib/bigfatfishbot

if ! id bigfatfishbot >/dev/null 2>&1; then
  useradd --system --user-group --home-dir "$state_dir" --shell /usr/sbin/nologin bigfatfishbot
fi
for channel in ilink wecom both; do
  if systemctl is-active --quiet "bigfatfishbot@$channel.service"; then
    printf '升级前请停止正在运行的 bigfatfishbot@%s.service。\n' "$channel" >&2
    exit 2
  fi
done
install -d -m 0755 "$install_dir"
install -d -m 0700 "$config_dir"
install -d -m 0700 -o bigfatfishbot -g bigfatfishbot "$state_dir"

if [ "$source_dir" != "$install_dir" ]; then
  install -d -m 0755 "$install_dir/src/bigfatfish/channels"
  install -m 0644 "$source_dir"/pyproject.toml "$source_dir"/uv.lock \
    "$source_dir"/.python-version "$install_dir/"
  install -m 0644 "$source_dir"/src/bigfatfish/*.py "$install_dir/src/bigfatfish/"
  install -m 0644 "$source_dir"/src/bigfatfish/channels/*.py "$install_dir/src/bigfatfish/channels/"
fi
if [ ! -e "$config_dir/bot.env" ]; then
  install -m 0600 "$source_dir/.env.example" "$config_dir/bot.env"
  sed -i "s|^DATA_DIR=.*|DATA_DIR=$state_dir|" "$config_dir/bot.env"
fi

# systemd 里的解释器由 root 安装，使用系统 Python 3.12，避免依赖 root 的私有 home。
PYTHON_BIN="$(command -v python3.12)" || {
  printf '请先安装系统级 Python 3.12，使其可由服务账号执行。\n' >&2
  exit 2
}
runuser -u bigfatfishbot -- "$PYTHON_BIN" --version >/dev/null
UV_NO_MANAGED_PYTHON=1 uv sync --project "$install_dir" --locked --no-dev \
  --no-editable --python "$PYTHON_BIN"
(cd "$install_dir" && runuser -u bigfatfishbot -- env DATA_DIR="$state_dir" .venv/bin/bigfatfish init-db)
install -m 0644 "$source_dir/deploy/bigfatfishbot@.service" /etc/systemd/system/
systemctl daemon-reload
printf '%s\n' "安装成功。编辑 $config_dir/bot.env，按 README 授权渠道后启用服务。"
