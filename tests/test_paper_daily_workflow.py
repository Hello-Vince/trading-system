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
    BrokerPosition,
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


def _bearish_bars_frame() -> pl.DataFrame:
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
            "open": [110.0, 109.0, 108.0, 107.0, 106.0],
            "high": [111.0, 110.0, 109.0, 108.0, 107.0],
            "low": [109.0, 108.0, 107.0, 106.0, 105.0],
            "close": [110.5, 109.5, 108.5, 107.5, 106.5],
            "volume": [1000, 1000, 1000, 1000, 1000],
        }
    )


def _store_with_bars(bars: pl.DataFrame) -> MagicMock:
    store = MagicMock()
    store.get_bytes.return_value = bars_to_parquet(
        bars.filter(pl.col("session_date") <= date(2026, 1, 14))
    )
    store.put_bytes = MagicMock()
    store.exists.return_value = True
    return store


async def _seed_release(
    session: AsyncSession,
    *,
    state: str = "active",
) -> tuple[User, PaperDeployment, Dataset]:
    owner = User(
        id=uuid.uuid4(),
        email="owner@example.com",
        password_hash="hash",
    )
    dataset = Dataset(
        id=uuid.uuid4(),
        owner_id=owner.id,
        source="import",
        state="ready",
        symbols=["SPY"],
        start_date=date(2026, 1, 10),
        end_date=date(2026, 1, 14),
        object_prefix="owners/test/datasets/1",
        content_hash="abc123",
        manifest={"end_date": "2026-01-14"},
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
    kill_switch = KillSwitch(id=1, engaged=False)
    session.add_all([owner, dataset, release, deployment, kill_switch])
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
    return owner, deployment, dataset


def _gateway(
    *,
    execution_day: date,
    positions: tuple[BrokerPosition, ...],
    calendar_days: tuple[date, ...],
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
        calendar=_calendar(*calendar_days),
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
    )


@pytest.mark.asyncio
async def test_run_daily_paper_session_cash_to_long(session: AsyncSession) -> None:
    _owner, deployment, _dataset = await _seed_release(session)
    execution_day = date(2026, 1, 15)
    bars = _bars_frame()
    store = _store_with_bars(bars)
    gateway = _gateway(
        execution_day=execution_day,
        positions=(),
        calendar_days=(date(2026, 1, 14), execution_day),
    )
    market_data = FakeMarketDataProvider(
        bars.filter(pl.col("session_date") >= date(2026, 1, 15))
    )
    result = await run_daily_paper_session(
        session,
        store,
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
    )
    assert result["outcome"] == "submitted"
    await session.refresh(deployment)
    assert deployment.expected_qty > 0


@pytest.mark.asyncio
async def test_run_daily_paper_session_long_to_cash(session: AsyncSession) -> None:
    _owner, deployment, _dataset = await _seed_release(session)
    deployment.expected_qty = Decimal("10")
    await session.flush()
    execution_day = date(2026, 1, 15)
    store = _store_with_bars(_bearish_bars_frame())
    gateway = _gateway(
        execution_day=execution_day,
        positions=(
            BrokerPosition(
                symbol="SPY",
                side="long",
                qty=Decimal("10"),
                avg_entry_price=Decimal("110"),
                current_price=Decimal("106"),
                market_value=Decimal("1060"),
                unrealized_pl=Decimal("-40"),
            ),
        ),
        calendar_days=(date(2026, 1, 14), execution_day),
    )
    market_data = FakeMarketDataProvider(
        _bearish_bars_frame().filter(pl.col("session_date") >= date(2026, 1, 15))
    )
    result = await run_daily_paper_session(
        session,
        store,
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="scheduled",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
    )
    assert result["outcome"] == "submitted"
    await session.refresh(deployment)
    assert deployment.expected_qty == 0


@pytest.mark.asyncio
async def test_run_daily_paper_session_no_change_records_no_trade(
    session: AsyncSession,
) -> None:
    _owner, deployment, _dataset = await _seed_release(session)
    long_qty = Decimal("100")
    deployment.expected_qty = long_qty
    await session.flush()
    execution_day = date(2026, 1, 15)
    store = _store_with_bars(_bars_frame())
    gateway = _gateway(
        execution_day=execution_day,
        positions=(
            BrokerPosition(
                symbol="SPY",
                side="long",
                qty=long_qty,
                avg_entry_price=Decimal("100"),
                current_price=Decimal("104"),
                market_value=long_qty * Decimal("104"),
                unrealized_pl=Decimal("400"),
            ),
        ),
        calendar_days=(date(2026, 1, 14), execution_day),
    )
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 15))
    )
    result = await run_daily_paper_session(
        session,
        store,
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
    )
    assert result["outcome"] == "no_trade"
    decision = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.id == uuid.UUID(result["decision_id"])
        )
    )
    assert decision is not None
    assert decision.no_trade_reason == "no_delta"


@pytest.mark.asyncio
async def test_run_daily_paper_session_paused_records_no_trade(
    session: AsyncSession,
) -> None:
    _owner, deployment, _dataset = await _seed_release(session, state="paused")
    execution_day = date(2026, 1, 15)
    gateway = _gateway(
        execution_day=execution_day,
        positions=(),
        calendar_days=(date(2026, 1, 14), execution_day),
    )
    store = _store_with_bars(_bars_frame())
    result = await run_daily_paper_session(
        session,
        store,
        gateway,
        FakeMarketDataProvider(_bars_frame().tail(1)),
        _settings(),
        deployment_id=deployment.id,
        trigger="scheduled",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
    )
    assert result["outcome"] == "no_trade"
    decision = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.id == uuid.UUID(result["decision_id"])
        )
    )
    assert decision is not None
    assert decision.no_trade_reason == "paused"


@pytest.mark.asyncio
async def test_run_daily_paper_session_replay_is_idempotent(
    session: AsyncSession,
) -> None:
    _owner, deployment, _dataset = await _seed_release(session)
    execution_day = date(2026, 1, 15)
    store = _store_with_bars(_bars_frame())
    gateway = _gateway(
        execution_day=execution_day,
        positions=(),
        calendar_days=(date(2026, 1, 14), execution_day),
    )
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 15))
    )
    workflow_id = f"paper-decision-{deployment.id}-2026-01-15"
    first = await run_daily_paper_session(
        session,
        store,
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=workflow_id,
    )
    second = await run_daily_paper_session(
        session,
        store,
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=workflow_id,
    )
    assert first["decision_id"] == second["decision_id"]
    assert gateway.submit_call_count == 1
    decisions = (
        await session.scalars(
            select(TradingDecision).where(
                TradingDecision.deployment_id == deployment.id,
                TradingDecision.as_of_session == date(2026, 1, 14),
            )
        )
    ).all()
    assert len(decisions) == 1


@pytest.mark.asyncio
async def test_run_daily_paper_session_cancelled_records_no_trade(
    session: AsyncSession,
) -> None:
    _owner, deployment, _dataset = await _seed_release(session)
    execution_day = date(2026, 1, 15)
    gateway = _gateway(
        execution_day=execution_day,
        positions=(),
        calendar_days=(date(2026, 1, 14), execution_day),
    )
    store = MagicMock()
    result = await run_daily_paper_session(
        session,
        store,
        gateway,
        None,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
        cancelled=True,
    )
    assert result["outcome"] == "no_trade"
    decision = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.id == uuid.UUID(result["decision_id"])
        )
    )
    assert decision is not None
    assert decision.no_trade_reason == "cancelled"


@pytest.mark.asyncio
async def test_run_daily_paper_session_trading_disabled(
    session: AsyncSession,
) -> None:
    _owner, deployment, _dataset = await _seed_release(session)
    gateway = _gateway(
        execution_day=date(2026, 1, 15),
        positions=(),
        calendar_days=(date(2026, 1, 14), date(2026, 1, 15)),
    )
    store = MagicMock()
    settings = Settings(
        jwt_secret="a-secure-test-secret-with-at-least-32-characters",
        trading_mode="disabled",
    )
    result = await run_daily_paper_session(
        session,
        store,
        gateway,
        None,
        settings,
        deployment_id=deployment.id,
        trigger="scheduled",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
    )
    assert result["outcome"] == "no_trade"
    decision = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.id == uuid.UUID(result["decision_id"])
        )
    )
    assert decision is not None
    assert decision.no_trade_reason == "trading_disabled"


@pytest.mark.asyncio
async def test_run_daily_paper_session_kill_switch_engaged(
    session: AsyncSession,
) -> None:
    _owner, deployment, _dataset = await _seed_release(session, state="active")
    kill_switch = await session.get(KillSwitch, 1)
    assert kill_switch is not None
    kill_switch.engaged = True
    await session.flush()
    execution_day = date(2026, 1, 15)
    store = _store_with_bars(_bars_frame())
    gateway = _gateway(
        execution_day=execution_day,
        positions=(),
        calendar_days=(date(2026, 1, 14), execution_day),
    )
    market_data = FakeMarketDataProvider(
        _bars_frame().filter(pl.col("session_date") >= date(2026, 1, 15))
    )
    result = await run_daily_paper_session(
        session,
        store,
        gateway,
        market_data,
        _settings(),
        deployment_id=deployment.id,
        trigger="manual",
        workflow_id=f"paper-decision-{deployment.id}-2026-01-15",
    )
    assert result["outcome"] == "no_trade"
    decision = await session.scalar(
        select(TradingDecision).where(
            TradingDecision.id == uuid.UUID(result["decision_id"])
        )
    )
    assert decision is not None
    assert decision.no_trade_reason == "kill_switch_engaged"
    assert gateway.submit_call_count == 0
