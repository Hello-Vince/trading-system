# Trading Research Service

A reproducible backend for low-frequency trading research using daily US equity
data. It collects or imports market data, validates and stores immutable datasets,
runs backtests as durable background jobs, and exposes results through an
authenticated REST API.

> [!IMPORTANT]
> This is research and backtesting software. It does not place live or paper
> orders, manage a portfolio, or provide investment advice. Broker connectivity
> stays disabled by default; when enabled in paper mode, the API exposes read-only
> account status and never submits orders.

## What the backend does

The backend provides the complete server-side workflow for testing a trading
idea:

1. **Authentication** — creates one owner account and issues short-lived JWT
   access tokens plus rotating refresh tokens.
2. **Market data ingestion** — downloads adjusted daily bars from Alpaca or
   imports a CSV/Parquet file.
3. **Data validation** — normalizes symbols and dates, validates prices and OHLC
   relationships, rejects duplicates, and writes a deterministic Parquet dataset.
4. **Dataset versioning** — records the data source, date range, symbols, content
   hash, and manifest so a backtest can be reproduced later.
5. **Durable job execution** — uses Temporal to run data preparation and
   backtests outside the HTTP request. Jobs can be inspected or cancelled.
6. **Strategy simulation** — runs long/cash daily strategies with configurable
   parameters, starting cash, commission, and slippage. Supported algorithms:
   `sma_trend_v1`, `donchian_trend_v1`, and `rsi_mean_reversion_v1`.
7. **Performance analysis** — compares the strategy with buy-and-hold and reports
   total return, CAGR, annualized volatility, Sharpe ratio, maximum drawdown,
   turnover, exposure, trade count, and ending equity.
8. **Artifact delivery** — stores and serves the summary, manifest, equity curve,
   positions, and trades for completed backtests.
9. **Strategy experiments** — ranks a reproducible SPY parameter grid for one
   selected algorithm on a training window, freezes the winner, and evaluates
   only that configuration on a separate holdout window.

## How the system works

A request moves through the backend as follows:

1. A client authenticates with the FastAPI service.
2. The client submits a dataset or backtest request.
3. FastAPI validates the request and stores its metadata in PostgreSQL.
4. FastAPI starts a Temporal workflow and immediately returns a job ID.
5. The worker executes the workflow and updates the job state as it progresses.
6. Dataset and backtest files are written to MinIO/S3 as immutable objects.
7. The client polls the job endpoint until it succeeds, fails, or is cancelled.
8. After success, the client reads the resource metadata and downloads its
   artifacts through the authenticated API.

### Local services

| Service | Function | Local address |
| --- | --- | --- |
| FastAPI | Authentication, datasets, jobs, backtests, and artifacts | <http://localhost:8000/docs> |
| Worker | Executes Temporal dataset and backtest workflows | Internal service |
| PostgreSQL | Stores users, tokens, jobs, datasets, and backtest metadata | Internal service |
| Temporal | Coordinates durable background workflows | `localhost:7233` |
| Temporal UI | Displays workflow history and status | <http://localhost:8233> |
| MinIO | Stores Parquet and JSON artifacts using the S3 API | `localhost:9000` |
| MinIO console | Displays locally stored objects | <http://localhost:9001> |

## Prerequisites

The application runs in containers and is independent of the host operating
system. You need:

- Git
- Docker Desktop or Docker Engine with Docker Compose v2
- `curl` for the command-line examples below

Python and project packages do not need to be installed on the host. Docker
builds the required Python 3.14 environment from the locked dependencies.

## Run locally

### 1. Clone and enter the project

```bash
git clone https://github.com/Hello-Vince/trading-system.git
cd trading-system
```

If the repository is already present, only change into its directory.

### 2. Create the local configuration

On macOS or Linux:

```bash
cp .env.example .env
```

On PowerShell:

```powershell
Copy-Item .env.example .env
```

Before using the service, edit `.env` and replace these development values:

```dotenv
JWT_SECRET=replace-with-at-least-32-random-characters
BOOTSTRAP_TOKEN=replace-with-one-time-bootstrap-token
```

To download market data from Alpaca, also set:

```dotenv
ALPACA_API_KEY=your-api-key
ALPACA_SECRET_KEY=your-secret-key
```

Alpaca credentials are not required when importing your own CSV or Parquet data.
Do not commit `.env` or real credentials.

Paper broker status is disabled by default. To enable read-only paper account
snapshots, set dedicated paper-trading credentials separately from the market-data
keys:

```dotenv
TRADING_MODE=paper
ALPACA_PAPER_API_KEY=your-paper-api-key
ALPACA_PAPER_SECRET_KEY=your-paper-secret-key
```

With `TRADING_MODE=disabled`, no trading client is constructed. The broker status
endpoint still reports the disabled state. Order submission remains unavailable in
this milestone.

### 3. Build and start the backend

```bash
docker compose up --build -d
```

The first build downloads the service images and installs the locked Python
dependencies. Later starts are faster.

### 4. Check that it is ready

```bash
docker compose ps
curl http://localhost:8000/ready
```

A ready API returns:

```json
{"status":"ready","postgres":"ok","temporal":"connected"}
```

Useful troubleshooting commands:

```bash
docker compose logs -f api worker
docker compose logs migrate
```

## Run your first trading research workflow

The commands below demonstrate the full research cycle: authenticate, prepare a
dataset, run a strategy simulation, and retrieve the results. Replace all values
inside angle brackets, including the brackets themselves.

You can also perform these operations interactively in Swagger at
<http://localhost:8000/docs>.

### 1. Create the owner account once

Use the `BOOTSTRAP_TOKEN` from `.env`. The password must contain at least 12
characters.

```bash
curl -X POST http://localhost:8000/api/v1/auth/bootstrap \
  -H 'Content-Type: application/json' \
  -H 'X-Bootstrap-Token: <your-bootstrap-token>' \
  -d '{"email":"owner@example.com","password":"replace-with-a-long-password"}'
```

Save the `access_token` and `refresh_token` from the response. Bootstrap succeeds
only once. On later sessions, log in instead:

```bash
curl -X POST http://localhost:8000/api/v1/auth/token \
  -H 'Content-Type: application/json' \
  -d '{"email":"owner@example.com","password":"replace-with-a-long-password"}'
```

Use the returned access token in every protected request:

```text
Authorization: Bearer <access-token>
```

### 2. Create a dataset

Choose either Alpaca or a local file.

#### Option A: download daily bars from Alpaca

This option requires the Alpaca credentials in `.env`. An explicit end date
makes the dataset reproducible.

```bash
curl -X POST http://localhost:8000/api/v1/datasets/alpaca \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-2010-2025' \
  -d '{
    "symbols":["SPY"],
    "start_date":"2010-01-01",
    "end_date":"2025-12-31",
    "feed":"iex",
    "adjustment":"all"
  }'
```

#### Option B: import CSV or Parquet data

Imported data must contain these columns:

```text
symbol,session_date,open,high,low,close,volume
```

The repository includes a small sample suitable for a quick demonstration:

```bash
curl -X POST http://localhost:8000/api/v1/datasets/import \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Idempotency-Key: sample-bars-v1' \
  -F 'adjustment=raw' \
  -F 'file=@tests/fixtures/sample_bars.csv;type=text/csv'
```

Both requests return a `resource_id` (the dataset ID), a `job_id`, and a
`status_url`. Reusing an idempotency key with the same request safely returns the
original job instead of creating duplicate work.

### 3. Wait for dataset preparation

Poll the returned job ID:

```bash
curl http://localhost:8000/api/v1/jobs/<dataset-job-id> \
  -H 'Authorization: Bearer <access-token>'
```

Continue when `state` is `succeeded`. If it is `failed`, inspect `error_code` and
`error_message`. You can also inspect the prepared dataset:

```bash
curl http://localhost:8000/api/v1/datasets/<dataset-id> \
  -H 'Authorization: Bearer <access-token>'
```

### 4. Submit a backtest

For a full Alpaca dataset, the reference 50/200-day SMA configuration is:

```bash
curl -X POST http://localhost:8000/api/v1/backtests \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-sma-50-200-v1' \
  -d '{
    "dataset_id":"<dataset-id>",
    "strategy":"sma_trend_v1",
    "parameters":{"symbol":"SPY","short_window":50,"long_window":200},
    "initial_cash":100000,
    "commission_bps":0,
    "slippage_bps":5
  }'
```

If you imported `tests/fixtures/sample_bars.csv`, use windows of 3 and 5 because
the sample is intentionally small:

```json
"parameters":{"symbol":"SPY","short_window":3,"long_window":5}
```

The strategy generates its signal from completed daily closes and fills an order
at the next session's open. It can be fully invested long or remain in cash.

### 5. Wait for the backtest

```bash
curl http://localhost:8000/api/v1/jobs/<backtest-job-id> \
  -H 'Authorization: Bearer <access-token>'
```

When the job succeeds, request the backtest record and metrics:

```bash
curl http://localhost:8000/api/v1/backtests/<backtest-id> \
  -H 'Authorization: Bearer <access-token>'
```

### 6. Download and review the results

Download the human-readable summary:

```bash
curl http://localhost:8000/api/v1/backtests/<backtest-id>/artifacts/summary.json \
  -H 'Authorization: Bearer <access-token>' \
  -o summary.json
```

Replace `summary.json` in the URL to download any completed artifact:

- `summary.json` — strategy and buy-and-hold performance metrics
- `manifest.json` — backtest inputs and artifact metadata
- `equity_curve.parquet` — strategy and benchmark equity by session
- `positions.parquet` — daily cash, quantity, price, equity, and exposure
- `trades.parquet` — simulated fills, quantities, notionals, and commissions

Review results as research evidence, compare multiple configurations, and account
for assumptions and overfitting before drawing conclusions. No step in this
workflow sends an order to a brokerage account.

## Run a SPY strategy experiment

Each experiment evaluates one strategy name and one parameter grid. For
`sma_trend_v1`, the grid is the Cartesian product of `short_windows` and
`long_windows`. For `donchian_trend_v1`, use `entry_windows` and `exit_windows`.
For `rsi_mean_reversion_v1`, use `periods`, `oversold_levels`, and
`overbought_levels`. Every grid may contain at most 100 candidates, and
walk-forward mode rejects more than 500 total training runs across all folds.
The dataset must contain enough SPY sessions before both scoring windows to warm
up the largest window required by the chosen strategy.

```bash
curl -X POST http://localhost:8000/api/v1/experiments \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-sma-experiment-v1' \
  -d '{
    "dataset_id":"<dataset-id>",
    "strategy":"sma_trend_v1",
    "symbol":"SPY",
    "parameter_grid":{
      "short_windows":[20,50,100],
      "long_windows":[150,200,250]
    },
    "training_window":{
      "start_date":"2012-01-01",
      "end_date":"2018-12-31"
    },
    "test_window":{
      "start_date":"2019-01-01",
      "end_date":"2025-12-31"
    },
    "initial_cash":100000,
    "commission_bps":0,
    "slippage_bps":5
  }'
```

Poll the returned job as for a dataset or backtest, then retrieve the experiment:

```bash
curl http://localhost:8000/api/v1/experiments/<experiment-id> \
  -H 'Authorization: Bearer <access-token>'
```

All candidates remain available through their `training_backtest_id`. Candidates
are ranked by training Sharpe ratio, then smaller drawdown magnitude, lower
turnover, strategy name, and strategy-specific parameter tie-breakers. Only the
frozen winner has a `test_backtest_id`; holdout results never participate in
ranking. Experiment artifacts are `summary.json`, `candidates.parquet`, and
`manifest.json`.

Example Donchian backtest:

```bash
curl -X POST http://localhost:8000/api/v1/backtests \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-donchian-v1' \
  -d '{
    "dataset_id":"<dataset-id>",
    "strategy":"donchian_trend_v1",
    "parameters":{"symbol":"SPY","entry_window":20,"exit_window":10},
    "initial_cash":100000,
    "commission_bps":0,
    "slippage_bps":5
  }'
```

Example RSI walk-forward experiment:

```bash
curl -X POST http://localhost:8000/api/v1/experiments \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-rsi-walk-forward-v1' \
  -d '{
    "dataset_id":"<dataset-id>",
    "strategy":"rsi_mean_reversion_v1",
    "symbol":"SPY",
    "parameter_grid":{
      "periods":[14,21],
      "oversold_levels":[25,30],
      "overbought_levels":[70,75]
    },
    "validation":{
      "mode":"walk_forward",
      "start_date":"2010-01-01",
      "end_date":"2025-12-31",
      "initial_training_years":5,
      "test_years":1,
      "step_years":1,
      "training_mode":"expanding"
    },
    "initial_cash":100000,
    "commission_bps":0,
    "slippage_bps":5
  }'
```

### Walk-forward validation

Walk-forward mode uses the same endpoint with a `validation` block instead of
fixed `training_window` / `test_window`. Each fold ranks every grid candidate on
an expanding training window, freezes the winner, and evaluates only that
configuration on the immediately following unseen test window. Combined
out-of-sample metrics are computed from the stitched daily equity curve, not by
averaging fold metrics.

```bash
curl -X POST http://localhost:8000/api/v1/experiments \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-sma-walk-forward-v1' \
  -d '{
    "dataset_id":"<dataset-id>",
    "strategy":"sma_trend_v1",
    "symbol":"SPY",
    "parameter_grid":{
      "short_windows":[20,50,100],
      "long_windows":[150,200,250]
    },
    "validation":{
      "mode":"walk_forward",
      "start_date":"2010-01-01",
      "end_date":"2025-12-31",
      "initial_training_years":5,
      "test_years":1,
      "step_years":1,
      "training_mode":"expanding"
    },
    "initial_cash":100000,
    "commission_bps":0,
    "slippage_bps":5
  }'
```

The experiment detail response includes a `folds` array with requested and
resolved train/test dates, candidate rankings, selected parameters, and winner
backtest IDs. Walk-forward artifacts are `summary.json`, `folds.parquet`,
`out_of_sample_equity.parquet`, and `manifest.json`. Read `summary.json` for
combined out-of-sample metrics and per-fold winners; use
`out_of_sample_equity.parquet` for the stitched equity curve rebased across folds.

> [!WARNING]
> Parameter search overfits. Expanding walk-forward windows reuse earlier test
> years as later training data, so folds are not independent. Re-running the
> same historical span repeatedly is not fresh evidence. Walk-forward validation
> improves research discipline but does not make a strategy deployable.

## Create an immutable strategy release

A strategy release is the controlled boundary between walk-forward research
evidence and any future paper deployment. Creating a release requires an explicit
choice of fold and candidate ordinal from a **ready walk-forward experiment**;
the service never promotes the highest historical return automatically.

```bash
curl -X POST http://localhost:8000/api/v1/strategy-releases \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-sma-release-v1' \
  -d '{
    "experiment_id":"<walk-forward-experiment-id>",
    "fold_number":1,
    "candidate_ordinal":0
  }'
```

Use the experiment detail response to read each fold candidate's `ordinal`. The
release starts in `draft` state and snapshots strategy parameters, dataset
content hash, execution assumptions, and software version. Approve it for paper
only after reviewing the evidence:

```bash
curl -X POST http://localhost:8000/api/v1/strategy-releases/<release-id>/approve-for-paper \
  -H 'Authorization: Bearer <access-token>' \
  -H 'Idempotency-Key: spy-sma-release-approve-v1'
```

Retire a release when it should no longer be used. Retirement is irreversible.
Download `manifest.json` from `/api/v1/strategy-releases/<release-id>/artifacts/manifest.json`
to reproduce the research inputs that backed the release.

> [!IMPORTANT]
> Strategy releases do not place orders by themselves. When `TRADING_MODE=paper`
> is configured with dedicated paper credentials, you can create paper deployments,
> activate them, and run an automatic weekday schedule (default 09:35 America/New_York)
> or manual run-now jobs through Temporal. Manual preview and submit endpoints
> remain available while a deployment is paused. With `TRADING_MODE=disabled`,
> paper deployment create/activate/run-now return 409 and no schedule is started.
> A global kill switch defaults to **engaged** in new environments. Disengage it
> with `POST /api/v1/kill-switch/disengage` before activating unattended paper
> deployments. Emergency flatten is paper-only and requires an explicit preview
> plus `confirmation: "FLATTEN"`.

## Stop or reset the local environment

Stop the services while preserving PostgreSQL and MinIO data:

```bash
docker compose down
```

Start them again with:

```bash
docker compose up -d
```

To remove all local application data, including the owner account, datasets, and
artifacts, explicitly remove the named volumes:

```bash
docker compose down --volumes
```

This reset is destructive and cannot be undone. CI may use
`docker compose down --volumes` for test isolation; that is not a restore
procedure. Restore drills must use `scripts/restore-local-verify.sh` with a
disposable `COMPOSE_PROJECT_NAME=trading-system-dr-*`.

## Development and verification

The staged path from the current research service to automatic paper trading and
an explicitly gated live pilot is documented in
[`docs/DEVELOPMENT_ROADMAP.md`](docs/DEVELOPMENT_ROADMAP.md). It includes scoped,
copy-ready Cursor requests and acceptance gates for every milestone.

If you have `uv` installed for host-side development, run all checks inside the
locked project environment:

```bash
uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Alternatively, run the test image without installing Python locally:

```bash
docker compose --profile test run --rm test
```

The credential-free end-to-end check imports the included sample data and runs a
small backtest:

```bash
./scripts/smoke-local.sh
```

With Alpaca credentials configured, set `OWNER_EMAIL` and `OWNER_PASSWORD` and
run `./scripts/smoke-alpaca.sh` for the opt-in provider-to-artifact smoke test.

## Research assumptions and limits

- Daily adjusted bars (`Adjustment.ALL`) and IEX are the Alpaca defaults.
- Signals use completed closes and orders fill at the next session's open.
- The reference strategy is long/cash only and uses fractional shares.
- There is no leverage, short selling, tax model, or explicit dividend cash
  ledger.
- Buy-and-hold uses the same eligible start date and execution-cost model.
- Experiment windows reset strategy and benchmark cash at their first scoring
  session while using earlier sessions only for indicator warmup.
- Experiments rank candidates without declaring a strategy deployable or suitable
  for live trading.
- Live trading, intraday data, portfolio management, and HFT are outside the
  current scope. Paper trading with automatic weekday scheduling is available
  when `TRADING_MODE=paper` and dedicated paper credentials are configured.

## Deployment boundary

The same application image accepts hosted PostgreSQL, Temporal, and S3-compatible
services through environment variables. `GET /live` and `GET /ready` report
process and dependency status without secrets. Authenticated
`GET /api/v1/ops/metrics` and `GET /api/v1/ops/alerts` expose paper operational
counters and alerts. Operator runbooks live in `docs/runbooks/`. Local
backup/restore drills use `scripts/backup-local.sh` and
`scripts/restore-local-verify.sh` with a disposable
`COMPOSE_PROJECT_NAME=trading-system-dr-*`. Production networking, TLS, secrets
management, and cloud infrastructure remain deployment concerns; this service
refuses default secrets and live credentials when `ENVIRONMENT=production`.
