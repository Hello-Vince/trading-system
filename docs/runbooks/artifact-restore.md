# Artifact restore

## Symptoms

- `/ready` reports `artifacts: unavailable`.
- Dataset, release, or decision artifact downloads return 404.

## Recovery

Object prefixes in PostgreSQL must match the restored bucket keys:

`owners/{owner_id}/datasets/{id}/`, `releases/{id}/`, and
`paper-deployments/{id}/sessions/{date}/`.

Local drill: `scripts/backup-local.sh` mirrors the MinIO bucket into
`BACKUP_DIR/minio/<timestamp>/bucket`. Restore by copying those objects into a
**disposable** MinIO instance, never by deleting `minio-data` on the named
project.

After restore, `HEAD` a known `bars.parquet` and download a release manifest
through the authenticated API.

## Do not

- Do not rewrite object prefixes in the database to point at a different bucket
  without restoring the bytes.
- Do not use `IfNoneMatch` conflicts as a signal to overwrite production
  artifacts.
