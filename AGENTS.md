# Trading System

Reproducible daily-equity research service (FastAPI, Temporal, PostgreSQL, MinIO).
Python `>=3.14,<3.15`. Locked deps via `uv`. Runtime is Docker Compose.

On a Windows host, use **WSL (Ubuntu)** for Python, `uv`, tests, and Docker.
Do not use Windows `python` (it is 3.10). See `docs/WSL_DEVELOPMENT.md`.

Follow one milestone at a time from `docs/DEVELOPMENT_ROADMAP.md`. Preserve
existing API behavior unless the milestone adds an additive interface. Keep
domain logic independent of FastAPI, SQLAlchemy, Temporal, and Alpaca SDK
models. Never add a live order path while implementing a paper-trading
milestone.

## Verification

```bash
uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
docker compose --profile test run --rm test
./scripts/smoke-local.sh
```

Rebuild images after application code changes (`docker compose up --build -d`
or `docker compose --profile test build test`). After schema changes, verify
Alembic upgrade and downgrade.

## Secrets

Never commit `.env`, credentials, or real API keys. Copy `.env.example` to
`.env` locally only. Put cloud secrets in the Cursor Cloud Agents Secrets tab,
not in git.

## Cursor Cloud specific instructions

Cloud agents run on Ubuntu, not the Windows laptop. Use `uv` and Docker from
this Linux VM. The default Cloud image does not include `uv`.
`.cursor/environment.json` runs `scripts/cursor-cloud-install.sh` during a
Build (installs `uv` 0.12.5 into `/usr/local/bin`, Python 3.14, Docker Compose
if missing, then `uv sync --frozen --all-groups`). At agent start,
`scripts/cursor-cloud-start.sh` launches `dockerd` because Cloud Agent PID 1 is
tini, so `sudo service docker start` is not available. Compose is required for
the API, worker, PostgreSQL, Temporal, and MinIO. This repo file overrides any
personal or team dashboard environment.

After Docker is up, verify changes with:

```bash
uv run pytest
./scripts/smoke-local.sh
```

`scripts/smoke-local.sh` runs `docker compose up --detach --build`. If bootstrap
returns 403, the script's `BOOTSTRAP_TOKEN` does not match Compose. Source the
same values Compose uses (`set -a && source .env && set +a`) or rely on the
defaults in `compose.yaml`. Do not create or commit a `.env` that contains real
secrets.

Alpaca market-data and paper keys are optional for unit tests and the
credential-free smoke path. To exercise live paper submit/reconcile on cloud,
add `TRADING_MODE=paper`, `ALPACA_PAPER_API_KEY`, and `ALPACA_PAPER_SECRET_KEY`
as Cursor Secrets. Do not paste those values into files, chat, or commits.
