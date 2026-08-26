#!/usr/bin/env bash
# Per-boot Docker daemon for Cursor Cloud agents.
#
# PID 1 is tini, not systemd, so `sudo service docker start` reports
# "unrecognized service" even after docker.io is installed.
set -euo pipefail

docker_ready() {
  docker info >/dev/null 2>&1
}

allow_agent_docker() {
  if [[ -S /var/run/docker.sock ]]; then
    sudo chmod 666 /var/run/docker.sock
  fi
}

if docker_ready; then
  exit 0
fi

allow_agent_docker
if docker_ready; then
  exit 0
fi

if ! pgrep -x dockerd >/dev/null 2>&1; then
  sudo sh -c 'setsid dockerd >/var/log/dockerd.log 2>&1 < /dev/null &'
fi

for _ in $(seq 1 30); do
  allow_agent_docker
  if docker_ready; then
    exit 0
  fi
  sleep 1
done

printf 'dockerd did not become ready\n' >&2
sudo tail -n 50 /var/log/dockerd.log >&2 || true
exit 1
