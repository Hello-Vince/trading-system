# Trading Research Service

A Python 3.14 service for reproducible, low-frequency trading research with daily
US equity data. FastAPI accepts authenticated dataset and backtest requests;
Temporal runs them durably; PostgreSQL stores metadata; and MinIO/S3 stores
immutable Parquet artifacts.

This is research software, not investment advice or a live execution system.

## WSL prerequisites

The authoritative workspace is Ubuntu WSL2, not Windows Python or OneDrive.

```bash
sudo usermod -aG docker "$USER"
# From PowerShell after the command above: wsl --shutdown
docker info
curl -LsSf -o /tmp/uv-install.sh https://astral.sh/uv/install.sh
sh /tmp/uv-install.sh
mkdir -p ~/src
git clone https://github.com/Hello-Vince/trading-system.git ~/src/trading-system
cd ~/src/trading-system
```

Do not install project dependencies into Ubuntu's system Python. `uv` creates
and maintains `.venv` using CPython 3.14.

## Local development

```bash
cp .env.example .env
# Replace JWT_SECRET and BOOTSTRAP_TOKEN; add Alpaca credentials for downloads.
uv sync --all-groups
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
docker compose up --build
```

Run the credential-free Compose integration test with
`./scripts/smoke-local.sh`. With Alpaca credentials configured on the worker,
set `OWNER_EMAIL` and `OWNER_PASSWORD` and run `./scripts/smoke-alpaca.sh` for
the opt-in provider-to-artifact smoke test.

Services:

- API and Swagger: <http://localhost:8000/docs>
- Temporal UI: <http://localhost:8233>
- MinIO console: <http://localhost:9001>

PostgreSQL, Temporal, and MinIO use Docker named volumes. No runtime data is
written to the source tree.

## First run

Bootstrap is available exactly once:

```bash
curl -X POST http://localhost:8000/api/v1/auth/bootstrap \
  -H 'Content-Type: application/json' \
  -H 'X-Bootstrap-Token: development-bootstrap-token' \
  -d '{"email":"owner@example.com","password":"replace-with-a-long-password"}'
```

Use the returned access token as `Authorization: Bearer <token>`. Create a
snapshot with an explicit end date:

```bash
curl -X POST http://localhost:8000/api/v1/datasets/alpaca \
  -H 'Authorization: Bearer <token>' \
  -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: spy-2010-2025' \
  -d '{"symbols":["SPY"],"start_date":"2010-01-01","end_date":"2025-12-31"}'
```

Poll the returned job URL. After the dataset succeeds, submit:

```json
{
  "dataset_id": "<dataset UUID>",
  "strategy": "sma_trend_v1",
  "parameters": {"symbol": "SPY", "short_window": 50, "long_window": 200},
  "initial_cash": 100000,
  "commission_bps": 0,
  "slippage_bps": 5
}
```

Completed backtests expose `summary.json`, `manifest.json`,
`equity_curve.parquet`, `positions.parquet`, and `trades.parquet` through the
authenticated artifact endpoint.

## Research assumptions

- Daily adjusted bars (`Adjustment.ALL`) and IEX are the Alpaca defaults.
- Signals use completed closes and orders fill at the next session's open.
- The reference strategy is long/cash only, uses fractional shares, and has no
  leverage, shorts, taxes, or explicit dividend cash ledger.
- Buy-and-hold uses the same eligible start and cost model.
- Live/paper trading, scheduling, UI, intraday data, and HFT are out of scope.

## Cloud boundary

The same image accepts hosted `DATABASE_URL`, Temporal address/namespace, and
S3 endpoint/bucket credentials. AWS infrastructure, TLS, WAF/API Gateway,
backups, and production operations are deliberately separate work.
