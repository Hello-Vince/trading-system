from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from time import monotonic
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client

from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerDisabled,
    BrokerGateway,
    BrokerUnavailable,
)
from trading_system.domain.data import InvalidMarketData
from trading_system.domain.interfaces import MarketDataProvider, MarketDataRequest
from trading_system.domain.observability import ComponentStatus, overall_readiness
from trading_system.infrastructure.database import Database

PROBE_TTL_SECONDS = 30.0


class ProbeCache:
    def __init__(self, ttl_seconds: float = PROBE_TTL_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._values: dict[str, tuple[float, ComponentStatus]] = {}

    def get(self, key: str) -> ComponentStatus | None:
        record = self._values.get(key)
        if record is None:
            return None
        expires_at, status = record
        if monotonic() >= expires_at:
            self._values.pop(key, None)
            return None
        return status

    def set(self, key: str, status: ComponentStatus) -> ComponentStatus:
        self._values[key] = (monotonic() + self._ttl_seconds, status)
        return status


_PROBE_CACHE = ProbeCache()


async def probe_postgres(session: AsyncSession) -> ComponentStatus:
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        return "unavailable"
    return "ok"


async def probe_temporal(
    client: Client, *, namespace: str, task_queue: str
) -> ComponentStatus:
    try:
        healthy = await client.service_client.check_health()
    except Exception:
        return "unavailable"
    if not healthy:
        return "unavailable"
    pollers = await activity_poller_count(
        client, namespace=namespace, task_queue=task_queue
    )
    if pollers == 0:
        return "degraded"
    return "ok"


async def activity_poller_count(
    client: Client, *, namespace: str, task_queue: str
) -> int | None:
    try:
        response = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=namespace,
                task_queue=TaskQueue(name=task_queue),
                task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY,
            )
        )
    except Exception:
        return None
    pollers = getattr(response, "pollers", None)
    if pollers is None:
        return None
    return len(list(pollers))


def probe_artifacts(ping: Callable[[], None]) -> ComponentStatus:
    try:
        ping()
    except Exception:
        return "unavailable"
    return "ok"


def probe_broker(gateway: BrokerGateway, *, trading_mode: str) -> ComponentStatus:
    cached = _PROBE_CACHE.get("broker")
    if cached is not None:
        return cached
    if trading_mode != "paper":
        return _PROBE_CACHE.set("broker", "disabled")
    try:
        gateway.get_clock()
    except BrokerDisabled:
        return _PROBE_CACHE.set("broker", "disabled")
    except BrokerUnavailable:
        return _PROBE_CACHE.set("broker", "unavailable")
    except Exception:
        return _PROBE_CACHE.set("broker", "unavailable")
    return _PROBE_CACHE.set("broker", "ok")


def probe_market_data(provider: MarketDataProvider | None) -> ComponentStatus:
    cached = _PROBE_CACHE.get("market_data")
    if cached is not None:
        return cached
    if provider is None:
        return _PROBE_CACHE.set("market_data", "unconfigured")
    try:
        today = date.today()
        provider.fetch_daily_bars(
            MarketDataRequest(
                symbols=("SPY",),
                start_date=today - timedelta(days=7),
                end_date=today,
            )
        )
    except InvalidMarketData:
        return _PROBE_CACHE.set("market_data", "ok")
    except Exception:
        return _PROBE_CACHE.set("market_data", "unavailable")
    return _PROBE_CACHE.set("market_data", "ok")


async def collect_readiness(
    *,
    database: Database,
    temporal: Client,
    settings: Settings,
    artifact_ping: Callable[[], None],
    gateway: BrokerGateway,
    market_data: MarketDataProvider | None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    postgres: ComponentStatus = "unavailable"
    try:
        if session is not None:
            postgres = await probe_postgres(session)
        else:
            async with database.sessions() as db_session:
                postgres = await probe_postgres(db_session)
    except Exception:
        postgres = "unavailable"
    temporal_status = await probe_temporal(
        temporal,
        namespace=settings.temporal_namespace,
        task_queue=settings.temporal_task_queue,
    )
    artifacts = probe_artifacts(artifact_ping)
    broker = probe_broker(gateway, trading_mode=settings.trading_mode)
    market = probe_market_data(market_data)
    status = overall_readiness(
        postgres=postgres,
        temporal=temporal_status,
        artifacts=artifacts,
        broker=broker,
        market_data=market,
    )
    return {
        "status": status,
        "postgres": postgres,
        "temporal": temporal_status,
        "artifacts": artifacts,
        "broker": broker,
        "market_data": market,
    }


def reset_probe_cache() -> None:
    _PROBE_CACHE._values.clear()
