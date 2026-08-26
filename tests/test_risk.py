from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from trading_system.application.risk import (
    disengage_kill_switch,
    engage_kill_switch,
    evaluate_and_persist,
    preview_emergency_flatten,
    require_risk_authorization_for_submit,
)
from trading_system.config import Settings
from trading_system.domain.broker import (
    BrokerAccount,
    BrokerAsset,
    MarketClock,
    MarketSession,
)
from trading_system.domain.risk import (
    DEFAULT_RISK_POLICY,
    RiskEvaluationContext,
    RiskPolicySnapshot,
    build_flatten_client_order_id,
    evaluate_risk,
    transition_kill_switch,
)
from trading_system.infrastructure.broker import FakeBrokerGateway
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


def _context(**overrides: object) -> RiskEvaluationContext:
    defaults = {
        "symbol": "SPY",
        "order_side": "buy",
        "order_qty": Decimal("10"),
        "sizing_price": Decimal("100"),
        "observed_qty": Decimal("0"),
        "target_qty": Decimal("10"),
        "account_equity": Decimal("100000"),
        "buying_power": Decimal("100000"),
        "reconciliation_status": "clean",
        "market_open": True,
        "asset_tradable": True,
        "as_of_session": date(2026, 1, 15),
        "last_bar_session": date(2026, 1, 15),
        "positions": (),
        "broker_available": True,
    }
    defaults.update(overrides)
    return RiskEvaluationContext(**defaults)  # type: ignore[arg-type]


def test_evaluate_risk_passes_default_limits() -> None:
    result = evaluate_risk(DEFAULT_RISK_POLICY, _context())
    assert result.authorized is True
    assert len(result.rules) == 11


def test_evaluate_risk_denies_excessive_order_notional() -> None:
    policy = RiskPolicySnapshot(
        max_position_notional=Decimal("1000000"),
        max_order_notional=Decimal("1000"),
        max_pct_account_equity=Decimal("1.00"),
        max_daily_turnover=Decimal("2.00"),
        max_bar_age_sessions=1,
    )
    result = evaluate_risk(
        policy,
        _context(order_qty=Decimal("100"), sizing_price=Decimal("100")),
    )
    assert result.authorized is False


def test_evaluate_risk_denies_insufficient_buying_power() -> None:
    result = evaluate_risk(
        DEFAULT_RISK_POLICY,
        _context(buying_power=Decimal("100"), order_qty=Decimal("10")),
    )
    assert result.authorized is False


def test_evaluate_risk_denies_stale_data() -> None:
    result = evaluate_risk(
        DEFAULT_RISK_POLICY,
        _context(
            as_of_session=date(2026, 1, 15),
            last_bar_session=date(2026, 1, 10),
        ),
    )
    assert result.authorized is False


def test_evaluate_risk_denies_non_spy_symbol() -> None:
    result = evaluate_risk(DEFAULT_RISK_POLICY, _context(symbol="QQQ"))
    assert result.authorized is False


def test_transition_kill_switch() -> None:
    assert transition_kill_switch("disengaged", "engage") == "engaged"
    assert transition_kill_switch("engaged", "disengage") == "disengaged"
    assert transition_kill_switch("engaged", "engage") is None


def test_build_flatten_client_order_id_is_stable() -> None:
    deployment_id = uuid.uuid4()
    preview_id = uuid.uuid4()
    first = build_flatten_client_order_id(
        deployment_id=deployment_id, preview_id=preview_id
    )
    second = build_flatten_client_order_id(
        deployment_id=deployment_id, preview_id=preview_id
    )
    assert first == second
    assert len(first) == 48


async def _seed(
    session: AsyncSession,
    *,
    kill_switch_engaged: bool = False,
) -> tuple[User, PaperDeployment, RiskPolicy, TradingDecision]:
    owner = User(id=uuid.uuid4(), email="owner@example.com", password_hash="hash")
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
        state="active",
        symbol="SPY",
        expected_qty=Decimal("0"),
        reconciliation_status="clean",
        request_hash="hash",
    )
    kill_switch = KillSwitch(id=1, engaged=kill_switch_engaged)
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
    decision = TradingDecision(
        id=uuid.uuid4(),
        deployment_id=deployment.id,
        as_of_session=date(2026, 1, 15),
        dataset_content_sha256="abc123",
        signal_long=True,
        observed_qty=Decimal("0"),
        target_qty=Decimal("10"),
        delta_qty=Decimal("10"),
        sizing_price=Decimal("100"),
        order_side="buy",
        order_qty=Decimal("10"),
        outcome="previewed",
        software_version="0.1.0",
    )
    session.add_all([policy, decision])
    await session.flush()
    return owner, deployment, policy, decision


def _gateway() -> FakeBrokerGateway:
    open_at = datetime(2026, 1, 15, 14, 30, tzinfo=UTC)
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
        clock=MarketClock(
            timestamp=open_at.replace(hour=15),
            is_open=True,
            next_open=open_at,
            next_close=open_at.replace(hour=21),
        ),
        calendar=(
            MarketSession(
                session_date=date(2026, 1, 15),
                open=open_at,
                close=open_at.replace(hour=21),
            ),
        ),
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
    )


@pytest.mark.asyncio
async def test_require_risk_authorization_blocks_kill_switch(
    session: AsyncSession,
) -> None:
    _owner, deployment, policy, decision = await _seed(
        session, kill_switch_engaged=True
    )
    kill_switch = await session.get(KillSwitch, 1)
    assert kill_switch is not None
    with pytest.raises(ValueError, match="kill switch is engaged"):
        await require_risk_authorization_for_submit(
            session,
            deployment=deployment,
            decision=decision,
            policy=policy,
            kill_switch=kill_switch,
            context=_context(),
        )


@pytest.mark.asyncio
async def test_engage_kill_switch_pauses_active_deployment(
    session: AsyncSession,
) -> None:
    owner, deployment, _policy, _decision = await _seed(session)
    gateway = _gateway()
    await disengage_kill_switch(session, actor_id=owner.id, idempotency_key=None)
    await engage_kill_switch(
        session, gateway, actor_id=owner.id, idempotency_key="engage-1"
    )
    await session.refresh(deployment)
    assert deployment.state == "paused"


@pytest.mark.asyncio
async def test_evaluate_and_persist_writes_all_rules(session: AsyncSession) -> None:
    _owner, deployment, policy, decision = await _seed(session)
    evaluation = await evaluate_and_persist(
        session,
        deployment=deployment,
        policy=policy,
        purpose="paper_submit",
        context=_context(),
        kill_switch_engaged=False,
        decision_id=decision.id,
    )
    assert evaluation.authorized is True


@pytest.mark.asyncio
async def test_preview_emergency_flatten_requires_position(
    session: AsyncSession,
) -> None:
    owner, deployment, _policy, _decision = await _seed(session)
    gateway = _gateway()
    with pytest.raises(ValueError, match="no SPY position"):
        await preview_emergency_flatten(
            session,
            gateway,
            _settings(),
            owner_id=owner.id,
            deployment_id=deployment.id,
            idempotency_key=None,
        )


@pytest.mark.asyncio
async def test_fake_broker_cancel_paper_order() -> None:
    gateway = _gateway()
    from trading_system.domain.broker import PaperMarketOrderRequest

    order = gateway.submit_paper_market_order(
        PaperMarketOrderRequest(
            symbol="SPY",
            qty=Decimal("5"),
            side="buy",
            client_order_id="cancel-test",
        )
    )
    gateway.set_order_status(order.client_order_id, provider_status="new")
    gateway.cancel_paper_order(order.id)
    assert gateway.cancel_call_count == 1
    cancelled = gateway.get_order_by_client_id("cancel-test")
    assert cancelled is not None
    assert cancelled.status == "cancelled"
