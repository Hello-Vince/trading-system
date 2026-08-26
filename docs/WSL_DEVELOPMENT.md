# WSL development on this machine

Last reviewed: 2026-08-25

This repository lives on the Windows filesystem under OneDrive and is developed
through **WSL 2 (Ubuntu)**. Use WSL for Python tooling, tests, and Docker. The
Windows shell alone does not have the versions this project requires.

## Environment summary

| Tool | Windows (PowerShell) | WSL (Ubuntu 26.04) |
|------|----------------------|---------------------|
| Python | 3.10.0 | **3.14.4** (`python3`, `python3.14`) |
| `uv` | Not installed | **0.12.5** at `~/.local/bin/uv` |
| Docker | Not on `PATH` | **29.7.2** + Compose **v5.5.0** |
| Project requires | — | Python `>=3.14,<3.15` |

WSL kernel: `6.18.x-microsoft-standard-WSL2`

Docker in WSL talks to the local engine through `unix:///var/run/docker.sock`
(Docker Desktop WSL integration). Start **Docker Desktop on Windows** before
running `docker compose` from WSL.

## Repository path

Windows:

```text
C:\Users\yin41\OneDrive\文件\GitHub\trading-system
```

WSL:

```bash
cd "/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system"
```

Always quote the path in shell commands because of the non-ASCII directory name
(`文件`).

The repo is on `/mnt/c`, so file I/O is slower than a native Linux home
directory. `uv` may warn that hardlinks are unavailable and fall back to copying
packages into `.venv`. That is expected here and does not block development.

## Recommended workflow

Open a **WSL terminal** (Ubuntu) and run commands from the project directory:

```bash
cd "/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system"
```

From **PowerShell or Cursor** on Windows, wrap the same commands:

```powershell
wsl bash -lc "cd '/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system' && <command>"
```

Use single quotes around the `cd` path inside the `bash -lc` string.

PowerShell note: `&&` is not valid in older PowerShell versions. Prefer the `wsl
bash -lc "..."` form instead of chaining Windows-side commands.

## Python and `uv` (host-side checks)

First-time setup inside WSL:

```bash
cd "/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system"
uv sync --all-groups
```

That creates `.venv/` in the repo and installs locked dependencies.

Run the standard verification suite:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Equivalent one-liner from PowerShell:

```powershell
wsl bash -lc "cd '/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system' && uv sync --all-groups && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest"
```

Do **not** use Windows `python` for this project. It is 3.10 and cannot satisfy
`requires-python = ">=3.14,<3.15"` in `pyproject.toml`.

## Docker (integration tests and local stack)

Ensure Docker Desktop is running, then from WSL:

```bash
cd "/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system"

# Run the test image (rebuild after code changes)
docker compose --profile test build test
docker compose --profile test run --rm test

# Start the full local stack
docker compose up --build -d

# Credential-free end-to-end smoke test
./scripts/smoke-local.sh
```

After changing application code, rebuild images before expecting Docker tests or
the API container to pick up new files:

```bash
docker compose --profile test build test
docker compose up --build -d
```

## `.env` and smoke tests

This machine keeps a project `.env` file. Docker Compose loads it automatically.
Shell scripts such as `scripts/smoke-local.sh` only see those values if they are
exported in the current shell.

If bootstrap fails with **403 Invalid bootstrap token**, the smoke script is
probably using its default `BOOTSTRAP_TOKEN` while Compose is using `.env`.

Run smoke with the same environment Compose uses:

```bash
cd "/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system"
set -a
source .env
set +a
./scripts/smoke-local.sh
```

Or from PowerShell:

```powershell
wsl bash -lc "cd '/mnt/c/Users/yin41/OneDrive/文件/GitHub/trading-system' && set -a && source .env && set +a && ./scripts/smoke-local.sh"
```

Never commit `.env` or paste real credentials into docs or chat.

## Quick health checks

From WSL:

```bash
# Tooling present
python3.14 --version
uv --version
docker --version

# Stack ready (after docker compose up)
curl -s http://localhost:8000/ready
curl -s http://localhost:8000/live
```

To verify a single endpoint inside the running API container without relying on
host bootstrap tokens:

```bash
docker compose exec -T api python - <<'PY'
import json, os, urllib.request, urllib.error
base = "http://localhost:8000"
# bootstrap or login, then GET /api/v1/broker/status
PY
```

## When things go wrong

**`uv: command not found` in WSL**

- Install uv in WSL or ensure `~/.local/bin` is on your `PATH`.

**`docker: command not found` or "Cannot connect to the Docker daemon"**

- Start Docker Desktop on Windows.
- Confirm WSL integration is enabled for your Ubuntu distro in Docker Desktop
  settings.

**Tests pass in WSL but Docker test image runs old code**

- Rebuild: `docker compose --profile test build test`

**Smoke test fails immediately on auth**

- Source `.env` before running the script (see above).
- Or reset local data: `docker compose down --volumes` (destructive).

**Cursor agent runs a command on Windows instead of WSL**

- Ask it to use `wsl bash -lc "..."`, or run verification yourself in an Ubuntu
  terminal.

## Related docs

- [`README.md`](../README.md) — project setup and API usage
- [`DEVELOPMENT_ROADMAP.md`](DEVELOPMENT_ROADMAP.md) — milestone plan and
  acceptance gates
