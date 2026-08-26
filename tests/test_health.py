from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from trading_system.application.health import (
    collect_readiness,
    probe_artifacts,
    probe_broker,
    probe_market_data,
    reset_probe_cache,
)
from trading_system.config import Settings
from trading_system.infrastructure.broker import (
    DisabledBrokerGateway,
    FakeBrokerGateway,
)
from trading_system.infrastructure.database import Database
from trading_system.infrastructure.market_data import FakeMarketDataProvider
from trading_system.infrastructure.models import Base


@pytest.fixture(autouse=True)
def _reset_cache() -> None:
    reset_probe_cache()


def _settings() -> Settings:
    return Settings(jwt_secret="a-secure-test-secret-with-at-least-32-characters")


def test_probe_artifacts_and_broker_codes() -> None:
    assert probe_artifacts(lambda: None) == "ok"

    def _fail() -> None:
        raise RuntimeError("denied")

    assert probe_artifacts(_fail) == "unavailable"
    assert probe_broker(DisabledBrokerGateway(), trading_mode="disabled") == "disabled"
    reset_probe_cache()
    assert (
        probe_broker(
            FakeBrokerGateway(failures={"get_clock": "timeout"}),
            trading_mode="paper",
        )
        == "unavailable"
    )
    reset_probe_cache()
    assert probe_broker(FakeBrokerGateway(), trading_mode="paper") == "ok"
    assert probe_market_data(None) == "unconfigured"
    reset_probe_cache()
    provider = FakeMarketDataProvider(
        pl.DataFrame(
            {
                "symbol": ["SPY"],
                "session_date": [date(2026, 1, 15)],
                "open": [1.0],
                "high": [1.0],
                "low": [1.0],
                "close": [1.0],
                "volume": [1],
            }
        )
    )
    assert probe_market_data(provider) == "ok"


@pytest.mark.asyncio
async def test_collect_readiness_ready_when_dependencies_ok() -> None:
    database = Database("sqlite+aiosqlite:///:memory:")
    temporal = AsyncMock()
    temporal.service_client.check_health = AsyncMock(return_value=True)
    temporal.workflow_service.describe_task_queue = AsyncMock(
        return_value=SimpleNamespace(pollers=["worker"])
    )
    payload = await collect_readiness(
        database=database,
        temporal=temporal,
        settings=_settings(),
        artifact_ping=lambda: None,
        gateway=DisabledBrokerGateway(),
        market_data=None,
    )
    assert payload["status"] == "ready"
    assert payload["postgres"] == "ok"
    assert payload["temporal"] == "ok"
    assert payload["artifacts"] == "ok"
    assert payload["broker"] == "disabled"
    assert payload["market_data"] == "unconfigured"
    await database.close()


@pytest.mark.asyncio
async def test_ready_http_status_and_no_secrets() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    database = Database.__new__(Database)
    database.engine = engine
    database.sessions = async_sessionmaker(engine, expire_on_commit=False)

    temporal = AsyncMock()
    temporal.service_client.check_health = AsyncMock(return_value=False)

    app = FastAPI()
    app.state.settings = _settings()
    app.state.database = database
    app.state.temporal_client = temporal
    app.state.artifact_store = SimpleNamespace(ping=lambda: None)
    app.state.broker_gateway = DisabledBrokerGateway()
    app.state.market_data_provider = None

    @app.get("/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready")
    async def ready() -> JSONResponse:
        payload = await collect_readiness(
            database=app.state.database,
            temporal=app.state.temporal_client,
            settings=app.state.settings,
            artifact_ping=app.state.artifact_store.ping,
            gateway=app.state.broker_gateway,
            market_data=app.state.market_data_provider,
        )
        code = 503 if payload["status"] == "not_ready" else 200
        return JSONResponse(payload, status_code=code)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        live_response = await client.get("/live")
        ready_response = await client.get("/ready")
    assert live_response.status_code == 200
    assert ready_response.status_code == 503
    body = ready_response.json()
    assert body["temporal"] == "unavailable"
    assert "secret" not in ready_response.text.lower()
    assert "minioadmin" not in ready_response.text
    await engine.dispose()


@pytest.mark.asyncio
async def test_ready_degraded_when_broker_unavailable() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    database = Database.__new__(Database)
    database.engine = engine
    database.sessions = async_sessionmaker(engine, expire_on_commit=False)
    temporal = AsyncMock()
    temporal.service_client.check_health = AsyncMock(return_value=True)
    temporal.workflow_service.describe_task_queue = AsyncMock(
        return_value=SimpleNamespace(pollers=["worker"])
    )
    payload = await collect_readiness(
        database=database,
        temporal=temporal,
        settings=Settings(
            jwt_secret="a-secure-test-secret-with-at-least-32-characters",
            trading_mode="paper",
            alpaca_paper_api_key="paper-key",
            alpaca_paper_secret_key="paper-secret",
        ),
        artifact_ping=lambda: None,
        gateway=FakeBrokerGateway(failures={"get_clock": "timeout"}),
        market_data=None,
    )
    assert payload["status"] == "degraded"
    assert payload["broker"] == "unavailable"
    assert payload["postgres"] == "ok"
    await engine.dispose()


@pytest.mark.asyncio
async def test_collect_readiness_not_ready_when_postgres_probe_fails() -> None:
    database = Database("sqlite+aiosqlite:///:memory:")
    temporal = AsyncMock()
    temporal.service_client.check_health = AsyncMock(return_value=True)
    temporal.workflow_service.describe_task_queue = AsyncMock(
        return_value=SimpleNamespace(pollers=["worker"])
    )

    class BoomSession:
        async def execute(self, _statement: object) -> None:
            raise RuntimeError("db down")

    payload = await collect_readiness(
        database=database,
        temporal=temporal,
        settings=_settings(),
        artifact_ping=lambda: None,
        gateway=DisabledBrokerGateway(),
        market_data=None,
        session=BoomSession(),  # type: ignore[arg-type]
    )
    assert payload["status"] == "not_ready"
    assert payload["postgres"] == "unavailable"
    await database.close()
