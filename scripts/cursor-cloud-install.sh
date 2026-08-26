#!/usr/bin/env bash
# Idempotent Cursor Cloud Build install.
#
# The default Cloud Agent image has no `uv` binary and ships Python 3.12, so
# `uv sync --all-groups` fails with "uv: command not found" (exit 127). This
# project requires Python >=3.14,<3.15 and Docker Compose for the local stack.
# Cursor snapshots disk only, so uv must land on a PATH that survives later
# agent shells.
set -euo pipefail

UV_VERSION="0.12.5"
export PATH="/usr/local/bin:${HOME}/.local/bin:${PATH}"

install_uv() {
  if command -v uv >/dev/null 2>&1; then
    return 0
  fi
  local tmp
  tmp="$(mktemp -d)"
  cleanup_uv_tmp() { rm -rf "${tmp}"; }
  trap cleanup_uv_tmp RETURN
  curl -LsSf "https://astral.sh/uv/${UV_VERSION}/install.sh" \
    | env UV_UNMANAGED_INSTALL="${tmp}" sh
  sudo install -m 755 "${tmp}/uv" /usr/local/bin/uv
  if [[ -x "${tmp}/uvx" ]]; then
    sudo install -m 755 "${tmp}/uvx" /usr/local/bin/uvx
  fi
  hash -r
}

install_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    return 0
  fi
  sudo apt-get update
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    docker.io \
    docker-compose-v2
  if getent group docker >/dev/null 2>&1; then
    sudo usermod -aG docker "${USER}"
  fi
}

install_uv
install_docker
uv python install 3.14
uv sync --frozen --all-groups
