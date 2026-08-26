#!/usr/bin/env bash
set -euo pipefail

# Backup local Compose Postgres databases and the MinIO bucket into BACKUP_DIR.
# This script never deletes volumes.

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${root}"

backup_dir="${BACKUP_DIR:-}"
if [[ -z "${backup_dir}" ]]; then
  printf 'BACKUP_DIR is required\n' >&2
  exit 1
fi
mkdir -p "${backup_dir}/postgres" "${backup_dir}/minio"

project="${COMPOSE_PROJECT_NAME:-trading-system}"
export COMPOSE_PROJECT_NAME="${project}"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
dump_dir="${backup_dir}/postgres/${timestamp}"
mkdir -p "${dump_dir}"

for db in trading temporal temporal_visibility; do
  docker compose exec -T postgres \
    pg_dump --username=trading --format=custom --file="/tmp/${db}.dump" "${db}"
  docker compose cp "postgres:/tmp/${db}.dump" "${dump_dir}/${db}.dump"
done

artifact_dir="${backup_dir}/minio/${timestamp}"
mkdir -p "${artifact_dir}"
docker compose exec -T minio \
  mc alias set local http://127.0.0.1:9000 "${S3_ACCESS_KEY:-minioadmin}" "${S3_SECRET_KEY:-minioadmin}" >/dev/null
docker compose exec -T minio \
  mc mirror --overwrite "local/${S3_BUCKET:-trading-system}" "/tmp/backup-mirror" >/dev/null || true
docker compose cp minio:/tmp/backup-mirror "${artifact_dir}/bucket" || mkdir -p "${artifact_dir}/bucket"

printf '%s\n' "${dump_dir}"
printf '%s\n' "${artifact_dir}"
