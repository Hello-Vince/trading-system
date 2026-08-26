from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import polars as pl
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from trading_system.api.dependencies import current_user
from trading_system.api.dependencies import session as session_dependency
from trading_system.api.ops import router as ops_router
from trading_system.application.paper_daily import run_daily_paper_session
from trading_system.application.paper_trading import _reconcile_deployment_orders
from trading_system.application.risk import engage_kill_switch
from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerAccount,
    BrokerAsset,
    BrokerPosition,
    MarketClock,
    MarketSession,
)
from trading_system.domain.data import bars_to_parquet
from trading_system.domain.risk import DEFAULT_RISK_POLICY
from trading_system.infrastructure.alerts import FailingAlertSink, RecordingAlertSink
from trading_system.infrastructure.broker import FakeBrokerGateway
from trading_system.infrastructure.market_data import FakeMarketDataProvider
from trading_system.infrastructure.models import (
    Base,
    BrokerOrderRecord,
    Dataset,
    KillSwitch,
    OperationalAlertRecord,
    OrderIntent,
    PaperDeployment,
    RiskPolicy,
    StrategyRelease,
    TradingDecision,
    User,
)


@pytest.fixture
async def session() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as value:
        yield value
    await engine.dispose()


def _settings() -> Settings:
    return Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="paper",
        alpaca_paper_api_key="paper-key",
        alpaca_paper_secret_key="paper-secret",
    )


def _open_clock(session_day: date) -> MarketClock:
    open_at = datetime.combine(session_day, datetime.min.time(), tzinfo=UTC).replace(
        hour=14, minute=30
    )
    close_at = open_at.replace(hour=21)
    return MarketClock(
        timestamp=open_at.replace(hour=15),
        is_open=True,
        next_open=open_at,
        next_close=close_at,
    )


def _calendar(*days: date) -> tuple[MarketSession, ...]:
    return tuple(
        MarketSession(
            session_date=day,
            open=datetime.combine(day, datetime.min.time(), tzinfo=UTC).replace(
                hour=14, minute=30
            ),
            close=datetime.combine(day, datetime.min.time(), tzinfo=UTC).replace(
                hour=21
            ),
        )
        for day in days
    )


def _bars_frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "symbol": ["SPY"] * 5,
            "session_date": [
                date(2026, 1, 9),
                date(2026, 1, 12),
                date(2026, 1, 13),
                date(2026, 1, 14),
                date(2026, 1, 15),
            ],
            "open": [100.0, 101.0, 102.0, 103.0, 104.0],
            "high": [101.0, 102.0, 103.0, 104.0, 105.0],
            "low": [99.0, 100.0, 101.0, 102.0, 103.0],
            "close": [100.5, 101.5, 102.5, 103.5, 104.5],
            "volume": [1000, 1000, 1000, 1000, 1000],
        }
    )


def _store_with_bars(bars: pl.DataFrame) -> MagicMock:
    store = MagicMock()
    store.get_bytes.return_value = bars_to_parquet(
        bars.filter(pl.col("session_date") <= date(2026, 1, 13))
    )
    store.put_bytes = MagicMock()
    store.exists.return_value = True
    return store


async def _seed(
    session: AsyncSession, *, state: str = "active"
) -> tuple[User, PaperDeployment]:
    owner = User(
        id=uuid.uuid4(),
        email=f"owner-{uuid.uuid4().hex[:12]}@example.com",
        password_hash="hash",
    )
    dataset = Dataset(
        id=uuid.uuid4(),
        owner_id=owner.id,
        source="import",
        state="ready",
        symbols=["SPY"],
        start_date=date(2026, 1, 10),
        end_date=date(2026, 1, 13),
        object_prefix="owners/test/datasets/1",
        content_hash="abc123",
        manifest={"end_date": "2026-01-13"},
    )
    release = StrategyRelease(
        id=uuid.uuid4(),
        owner_id=owner.id,
        state="approved_for_paper",
        strategy_name="sma_trend_v1",
        strategy_version="v1",
        symbol="SPY",
        parameters={"symbol": "SPY", "short_window": 2, "long_window": 3},
        dataset_id=dataset.id,
        dataset_content_sha256="abc123",
        experiment_id=uuid.uuid4(),
        fold_number=1,
        candidate_ordinal=0,
        training_backtest_id=uuid.uuid4(),
        execution={"model": "signal_on_completed_close_fill_next_open"},
        software_version="0.1.0",
        object_prefix="owners/test/releases/1",
        request_hash="hash",
    )
    deployment = PaperDeployment(
        id=uuid.uuid4(),
        owner_id=owner.id,
        release_id=release.id,
        state=state,
        symbol="SPY",
        expected_qty=Decimal("0"),
        reconciliation_status="clean",
        request_hash="hash",
    )
    session.add_all([owner, dataset, release, deployment])
    if await session.get(KillSwitch, 1) is None:
        session.add(KillSwitch(id=1, engaged=False))
    await session.flush()
    policy = RiskPolicy(
        id=uuid.uuid4(),
        owner_id=owner.id,
        deployment_id=deployment.id,
        version=1,
        max_position_notional=DEFAULT_RISK_POLICY.max_position_notional,
        max_order_notional=DEFAULT_RISK_POLICY.max_order_notional,
        max_pct_account_equity=DEFAULT_RISK_POLICY.max_pct_account_equity,
        max_daily_turnover=DEFAULT_RISK_POLICY.max_daily_turnover,
        max_bar_age_sessions=DEFAULT_RISK_POLICY.max_bar_age_sessions,
        request_hash="policy-hash",
    )
    deployment.risk_policy_id = policy.id
    session.add(policy)
    await session.flush()
    return owner, deployment


def _gateway(
    execution_day: date,
    positions: tuple[BrokerPosition, ...] = (),
    **kwargs: object,
) -> FakeBrokerGateway:
    return FakeBrokerGateway(
        account=BrokerAccount(
            status="ACTIVE",
            currency="USD",
            cash=Decimal("100000"),
            equity=Decimal("100000"),
            buying_power=Decimal("100000"),
            trading_blocked=False,
            account_blocked=False,
            shorting_enabled=False,
            pattern_day_trader=False,
            multiplier="1",
        ),
        clock=_open_clock(execution_day),
        calendar=_calendar(date(2026, 1, 14), execution_day),
        asset=BrokerAsset(
            symbol="SPY",
            status="active",
            tradable=True,
            fractionable=True,
            shortable=False,
            marginable=True,
            asset_class="us_equity",
            exchange="ARCA",
        ),
        positions=positions,
        orders=(),
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_stale_data_and_broker_outage_alerts(session: AsyncSession) -> None:
    _owner, deployment = await _seed(session)
    recorder = RecordingAlertSink()
    store = _store_with_bars(_bars_frame())
    stale_provider = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") == date(2026, 1, 12))
    )
    result = await run_daily_paper_session(
        session,
        store,
        _gateway(date(2026, 1, 15)),
        stale_provider,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
        alert_sinks=(recorder,),
    )
    assert result["outcome"] == "no_trade"
    kinds = {alert.kind for alert in recorder.alerts}
    assert "stale_data" in kinds

    outage = RecordingAlertSink()
    await run_daily_paper_session(
        session,
        MagicMock(),
        _gateway(date(2026, 1, 15), failures={"get_clock": "timeout"}),
        None,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-outage",
        alert_sinks=(outage,),
    )
    assert any(alert.kind == "broker_outage" for alert in outage.alerts)


@pytest.mark.asyncio
async def test_drift_and_kill_switch_alerts(session: AsyncSession) -> None:
    _owner, deployment = await _seed(session)
    deployment.expected_qty = Decimal("10")
    await session.flush()
    recorder = RecordingAlertSink()
    store = MagicMock()
    store.get_bytes.return_value = bars_to_parquet(
        _bars_frame().filter(pl.col("session_date") <= date(2026, 1, 14))
    )
    store.put_bytes = MagicMock()
    await run_daily_paper_session(
        session,
        store,
        _gateway(date(2026, 1, 15), positions=()),
        FakeMarketDataProvider(
            _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 15))
        ),
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
        alert_sinks=(recorder,),
    )
    assert any(alert.kind == "position_drift" for alert in recorder.alerts)

    kill_recorder = RecordingAlertSink()
    from trading_system.application.observability import bind_alert_sinks

    bind_alert_sinks((kill_recorder,))
    await engage_kill_switch(
        session,
        FakeBrokerGateway(orders=()),
        actor_id=_owner.id,
        idempotency_key="kill-1",
    )
    assert any(alert.kind == "kill_switch_engaged" for alert in kill_recorder.alerts)


@pytest.mark.asyncio
async def test_unresolved_order_emits_failed_reconciliation(
    session: AsyncSession,
) -> None:
    _owner, deployment = await _seed(session)
    decision = TradingDecision(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
        as_of_session=date(2026, 1, 13),
        dataset_content_sha256="abc123",
        signal_long=True,
        observed_qty=Decimal("0"),
        target_qty=Decimal("1"),
        delta_qty=Decimal("1"),
        sizing_price=Decimal("100"),
        order_side="buy",
        order_qty=Decimal("1"),
        outcome="submitted",
        trigger="manual",
        software_version="0.1.0",
    )
    intent = OrderIntent(
        id=uuid.uuid4(),
        decision_id=decision.id,
        client_order_id="unresolved-client-order-id-0001",
        state="submitted",
        side="buy",
        qty=Decimal("1"),
    )
    record = BrokerOrderRecord(
        id=uuid.uuid4(),
        intent_id=intent.id,
        client_order_id=intent.client_order_id,
        broker_order_id="broker-1",
        status="submitted",
        filled_qty=Decimal("0"),
    )
    session.add_all([decision, intent, record])
    await session.flush()
    recorder = RecordingAlertSink()
    await _reconcile_deployment_orders(
        session,
        _gateway(date(2026, 1, 15)),
        deployment,
        as_of_session=date(2026, 1, 15),
        sinks=(recorder,),
    )
    assert deployment.reconciliation_status == "unresolved_order"
    assert any(alert.kind == "failed_reconciliation" for alert in recorder.alerts)


@pytest.mark.asyncio
async def test_alert_replay_is_idempotent_and_sink_failure_is_isolated(
    session: AsyncSession,
) -> None:
    _owner, deployment = await _seed(session)
    recorder = RecordingAlertSink()
    failing = FailingAlertSink()
    store = _store_with_bars(_bars_frame())
    provider = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") == date(2026, 1, 12))
    )
    first = await run_daily_paper_session(
        session,
        store,
        _gateway(date(2026, 1, 15)),
        provider,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
        alert_sinks=(failing, recorder),
    )
    second = await run_daily_paper_session(
        session,
        store,
        _gateway(date(2026, 1, 15)),
        provider,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
        alert_sinks=(recorder,),
    )
    assert first["decision_id"] == second["decision_id"]
    assert first["outcome"] == "no_trade"
    rows = (
        await session.scalars(
            select(OperationalAlertRecord).where(
                OperationalAlertRecord.deployment_id == deployment.id
            )
        )
    ).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_ops_metrics_requires_auth(session: AsyncSession) -> None:
    app = FastAPI()
    app.state.settings = _settings()
    app.include_router(ops_router, prefix="/api/v1")

    async def override_session() -> AsyncSession:
        yield session

    app.dependency_overrides[session_dependency] = override_session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/v1/ops/metrics")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_ops_metrics_and_alerts_for_owner(session: AsyncSession) -> None:
    owner, deployment = await _seed(session)
    recorder = RecordingAlertSink()
    store = _store_with_bars(_bars_frame())
    await run_daily_paper_session(
        session,
        store,
        _gateway(date(2026, 1, 15)),
        FakeMarketDataProvider(
            _bars_frame().filter(pl.col("session_date") == date(2026, 1, 12))
        ),
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
        alert_sinks=(recorder,),
    )
    app = FastAPI()
    app.state.settings = _settings()
    app.include_router(ops_router, prefix="/api/v1")

    async def override_session() -> AsyncSession:
        yield session

    async def override_user() -> User:
        return owner

    app.dependency_overrides[session_dependency] = override_session
    app.dependency_overrides[current_user] = override_user
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        metrics = await client.get("/api/v1/ops/metrics")
        alerts = await client.get("/api/v1/ops/alerts")
    assert metrics.status_code == 200
    body = metrics.json()
    assert "outcome_counts" in body
    assert "secret" not in metrics.text.lower()
    assert alerts.status_code == 200
    assert alerts.json()[0]["kind"] in {"stale_data", "missing_bars"}
