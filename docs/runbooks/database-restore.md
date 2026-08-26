# Database restore

## Symptoms

- API `/ready` reports `postgres: unavailable`.
- Jobs and paper state are missing after a host failure.

## Recovery

Application state lives in the `trading` database. Temporal history lives in
`temporal` and `temporal_visibility`. Restore all three from the same backup
set.

Use the local drill only:

```bash
BACKUP_DIR=/tmp/trading-backup ./scripts/backup-local.sh
COMPOSE_PROJECT_NAME=trading-system-dr-drill \
  BACKUP_DIR=/tmp/trading-backup \
  ./scripts/restore-local-verify.sh
```

`restore-local-verify.sh` refuses any `COMPOSE_PROJECT_NAME` that does not match
`trading-system-dr-*` and never runs `docker compose down --volumes` against the
default `trading-system` project.

CI `docker compose down --volumes` is test isolation, not a restore procedure.

## Do not

- Do not drop the named `postgres-data` volume to "force a refresh".
- Do not restore Temporal DBs from a different timestamp than `trading`.
