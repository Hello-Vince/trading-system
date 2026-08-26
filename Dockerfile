# syntax=docker/dockerfile:1.7
FROM ghcr.io/astral-sh/uv:0.12.5 AS uv

FROM python:3.14.7-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
RUN groupadd --system app && useradd --system --gid app --create-home app
WORKDIR /app
COPY --from=uv /uv /uvx /bin/
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
RUN uv sync --frozen --no-dev && chown -R app:app /app
USER app
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000

FROM app AS test
COPY --chown=app:app tests ./tests
COPY --chown=app:app scripts ./scripts
RUN uv sync --frozen --all-groups
CMD ["pytest"]

FROM app AS runtime
CMD ["uvicorn", "trading_system.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
