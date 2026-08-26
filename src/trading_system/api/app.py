from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter
from typing import Any

import sentry_sdk
import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from starlette.middleware.base import RequestResponseEndpoint

from trading_system import __version__
from trading_system.api import (
    auth,
    backtests,
    broker,
    datasets,
    experiments,
    jobs,
    paper_deployments,
    releases,
    risk,
)
from trading_system.config import get_settings
from trading_system.infrastructure.broker import build_broker_gateway
from trading_system.infrastructure.database import Database
from trading_system.infrastructure.paper_schedule import ensure_paper_dispatch_schedule
from trading_system.infrastructure.storage import S3ArtifactStore
from trading_system.infrastructure.temporal import connect_temporal
from trading_system.logging import configure_logging


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.sentry_dsn:
        sentry_sdk.init(dsn=settings.sentry_dsn, environment=settings.environment)
    database = Database(settings.database_url)
    temporal = await connect_temporal(settings)
    await ensure_paper_dispatch_schedule(temporal, settings)
    store = S3ArtifactStore(
        bucket=settings.s3_bucket,
        region=settings.s3_region,
        endpoint_url=settings.s3_endpoint_url,
        access_key=settings.s3_access_key.get_secret_value(),
        secret_key=settings.s3_secret_key.get_secret_value(),
    )
    app.state.settings = settings
    app.state.database = database
    app.state.temporal_client = temporal
    app.state.artifact_store = store
    app.state.broker_gateway = build_broker_gateway(settings)
    structlog.get_logger(__name__).info("api.started", environment=settings.environment)
    yield
    await database.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Trading Research API",
        version=__version__,
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))[:128]
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        started = perf_counter()
        logger = structlog.get_logger("trading_system.request")
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "request.failed",
                duration_ms=round((perf_counter() - started) * 1000, 2),
            )
            raise
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "request.completed",
            status_code=response.status_code,
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )
        structlog.contextvars.clear_contextvars()
        return response

    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(datasets.router, prefix="/api/v1")
    app.include_router(backtests.router, prefix="/api/v1")
    app.include_router(experiments.router, prefix="/api/v1")
    app.include_router(releases.router, prefix="/api/v1")
    app.include_router(broker.router, prefix="/api/v1")
    app.include_router(paper_deployments.router, prefix="/api/v1")
    app.include_router(risk.router, prefix="/api/v1")
    app.include_router(jobs.router, prefix="/api/v1")

    @app.get("/live", tags=["health"])
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", tags=["health"])
    async def ready() -> dict[str, Any]:
        database: Database = app.state.database
        async with database.sessions() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "ready", "postgres": "ok", "temporal": "connected"}

    return app


app = create_app()
