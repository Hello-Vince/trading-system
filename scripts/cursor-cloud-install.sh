#!/usr/bin/env bash
set -euo pipefail

# Idempotent Cloud Agent Build install. Cursor snapshots disk only, so this
# must put uv on a PATH that survives into later agent shells.

if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/0.12.5/install.sh | sh
  export PATH="${HOME}/.local/bin:${PATH}"
  if [ -x "${HOME}/.local/bin/uv" ] && [ ! -x /usr/local/bin/uv ]; then
    sudo install -m 0755 "${HOME}/.local/bin/uv" /usr/local/bin/uv
    sudo install -m 0755 "${HOME}/.local/bin/uvx" /usr/local/bin/uvx
  fi
fi

uv python install 3.14
uv sync --all-groups
