from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import polars as pl
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from trading_system.application.paper_daily import run_daily_paper_session
from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerAccount,
    BrokerAsset,
    MarketClock,
    MarketSession,
)
from trading_system.domain.data import bars_to_parquet
from trading_system.domain.risk import DEFAULT_RISK_POLICY
from trading_system.infrastructure.broker import FakeBrokerGateway
from trading_system.infrastructure.market_data import FakeMarketDataProvider
from trading_system.infrastructure.models import (
    Base,
    Dataset,
    KillSwitch,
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


def _store() -> MagicMock:
    store = MagicMock()
    store.get_bytes.return_value = bars_to_parquet(
        _bars_frame().filter(pl.col("session_date") <= date(2026, 1, 13))
    )
    store.put_bytes = MagicMock()
    store.exists.return_value = True
    return store


async def _seed(session: AsyncSession) -> PaperDeployment:
    owner = User(id=uuid.uuid4(), email="owner@example.com", password_hash="hash")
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
        state="active",
        symbol="SPY",
        expected_qty=Decimal("0"),
        reconciliation_status="clean",
        request_hash="hash",
    )
    session.add_all(
        [owner, dataset, release, deployment, KillSwitch(id=1, engaged=False)]
    )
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
    await session.commit()
    return deployment


def _gateway(
    execution_day: date,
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
        positions=(),
        orders=(),
        **kwargs,  # type: ignore[arg-type]
    )


async def _retry_after_crash(
    session: AsyncSession,
    deployment: PaperDeployment,
    gateway: FakeBrokerGateway,
    market_data: FakeMarketDataProvider,
) -> dict[str, str]:
    deployment_id = deployment.id
    workflow_id = f"paper-decision-{deployment_id}-2026-01-15"
    with pytest.raises(RuntimeError, match="injected crash"):
        await run_daily_paper_session(
            session,
            _store(),
            gateway,
            market_data,
            _settings(),
            deployment_id=deployment_id,
            trigger="manual",
            workflow_id=workflow_id,
        )
    await session.rollback()
    recovered = await run_daily_paper_session(
        session,
        _store(),
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment_id,
        trigger="manual",
        workflow_id=workflow_id,
    )
    return recovered


@pytest.mark.asyncio
async def test_restart_during_reconcile_does_not_duplicate_orders(
    session: AsyncSession,
) -> None:
    deployment = await _seed(session)
    gateway = _gateway(date(2026, 1, 15), crash_on_call={"list_positions": 1})
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 14))
    )
    result = await _retry_after_crash(session, deployment, gateway, market_data)
    assert result["outcome"] == "submitted"
    assert gateway.submit_call_count == 1


@pytest.mark.asyncio
async def test_restart_during_clock_does_not_duplicate_orders(
    session: AsyncSession,
) -> None:
    deployment = await _seed(session)
    gateway = _gateway(date(2026, 1, 15), crash_on_call={"get_clock": 1})
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 14))
    )
    result = await _retry_after_crash(session, deployment, gateway, market_data)
    assert result["outcome"] == "submitted"
    assert gateway.submit_call_count == 1


@pytest.mark.asyncio
async def test_restart_during_bar_refresh_does_not_duplicate_orders(
    session: AsyncSession,
) -> None:
    deployment = await _seed(session)
    gateway = _gateway(date(2026, 1, 15))
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 14)),
        crash_on_fetch_call=1,
    )
    result = await _retry_after_crash(session, deployment, gateway, market_data)
    assert result["outcome"] == "submitted"
    assert gateway.submit_call_count == 1


@pytest.mark.asyncio
async def test_restart_after_decision_before_submit_reuses_decision(
    session: AsyncSession,
) -> None:
    deployment = await _seed(session)
    deployment_id = deployment.id
    gateway = _gateway(date(2026, 1, 15), crash_on_call={"get_clock": 2})
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 14))
    )
    result = await _retry_after_crash(session, deployment, gateway, market_data)
    decisions = (
        await session.scalars(
            select(TradingDecision).where(
                TradingDecision.deployment_id == deployment_id
            )
        )
    ).all()
    assert result["outcome"] == "submitted"
    assert len(decisions) == 1
    assert gateway.submit_call_count == 1


@pytest.mark.asyncio
async def test_timeout_then_replay_uses_same_client_order_id(
    session: AsyncSession,
) -> None:
    deployment = await _seed(session)
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 14))
    )
    gateway = _gateway(date(2026, 1, 15))
    original_submit = gateway.submit_paper_market_order

    def submit_with_timeout(request: object) -> object:
        from trading_system.domain.broker import PaperMarketOrderRequest

        assert isinstance(request, PaperMarketOrderRequest)
        gateway._timeout_client_order_ids = frozenset({request.client_order_id})
        return original_submit(request)

    gateway.submit_paper_market_order = submit_with_timeout  # type: ignore[method-assign]
    workflow_id = f"paper-decision-{deployment.id}-2026-01-15"
    first = await run_daily_paper_session(
        session,
        _store(),
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=workflow_id,
    )
    second = await run_daily_paper_session(
        session,
        _store(),
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=workflow_id,
    )
    assert first["decision_id"] == second["decision_id"]
    intents = (
        await session.scalars(
            select(OrderIntent)
            .join(TradingDecision, TradingDecision.id == OrderIntent.decision_id)
            .where(TradingDecision.deployment_id == deployment.id)
        )
    ).all()
    assert len(intents) == 1
    assert gateway.submit_call_count == 1


@pytest.mark.asyncio
async def test_restart_during_final_reconcile_does_not_duplicate_orders(
    session: AsyncSession,
) -> None:
    deployment = await _seed(session)
    deployment_id = deployment.id
    gateway = _gateway(date(2026, 1, 15), crash_on_call={"list_positions": 4})
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 14))
    )
    result = await _retry_after_crash(session, deployment, gateway, market_data)
    assert result["outcome"] == "submitted"
    assert gateway.submit_call_count == 1
    decisions = (
        await session.scalars(
            select(TradingDecision).where(
                TradingDecision.deployment_id == deployment_id
            )
        )
    ).all()
    assert len(decisions) == 1
