#!/usr/bin/env bash
set -euo pipefail

# Restore dumps into a disposable Compose project and verify they load.
# Refuses to run against the default application project and never deletes
# named production volumes.

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${root}"

project="${COMPOSE_PROJECT_NAME:-}"
if [[ ! "${project}" =~ ^trading-system-dr-[A-Za-z0-9_-]+$ ]]; then
  printf 'refusing to operate on non-disposable compose project: %s\n' "${project:-<empty>}" >&2
  printf 'set COMPOSE_PROJECT_NAME=trading-system-dr-<id>\n' >&2
  exit 1
fi

backup_root="${BACKUP_DIR:-}"
if [[ -z "${backup_root}" ]]; then
  printf 'BACKUP_DIR is required\n' >&2
  exit 1
fi

dump_dir="$(ls -1d "${backup_root}/postgres/"* 2>/dev/null | tail -n 1 || true)"
if [[ -z "${dump_dir}" || ! -d "${dump_dir}" ]]; then
  printf 'no postgres dumps found under %s/postgres\n' "${backup_root}" >&2
  exit 1
fi

cleanup() {
  docker compose -f compose.yaml -p "${project}" down --volumes --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker compose -f compose.yaml -p "${project}" up -d postgres
for _ in $(seq 1 30); do
  if docker compose -f compose.yaml -p "${project}" exec -T postgres \
    pg_isready -U trading -d trading >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

docker compose -f compose.yaml -p "${project}" exec -T postgres \
  psql --username=trading --dbname=postgres -c "CREATE DATABASE temporal;" >/dev/null 2>&1 || true
docker compose -f compose.yaml -p "${project}" exec -T postgres \
  psql --username=trading --dbname=postgres -c "CREATE DATABASE temporal_visibility;" >/dev/null 2>&1 || true

for db in trading temporal temporal_visibility; do
  if [[ -f "${dump_dir}/${db}.dump" ]]; then
    docker compose -f compose.yaml -p "${project}" cp \
      "${dump_dir}/${db}.dump" "postgres:/tmp/${db}.dump"
    docker compose -f compose.yaml -p "${project}" exec -T postgres \
      pg_restore --username=trading --dbname="${db}" --clean --if-exists "/tmp/${db}.dump" \
      >/dev/null 2>&1 || \
    docker compose -f compose.yaml -p "${project}" exec -T postgres \
      pg_restore --username=trading --dbname="${db}" "/tmp/${db}.dump"
  fi
done

docker compose -f compose.yaml -p "${project}" exec -T postgres \
  psql --username=trading --dbname=trading -c "SELECT 1 FROM alembic_version;" >/dev/null
docker compose -f compose.yaml -p "${project}" exec -T postgres \
  psql --username=trading --dbname=trading -c "SELECT 1 FROM information_schema.tables WHERE table_name = 'operational_alerts';" >/dev/null

printf 'restore verification succeeded for %s using %s\n' "${project}" "${dump_dir}"
