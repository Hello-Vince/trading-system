from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import polars as pl
import pytest

from trading_system.domain.broker import MarketClock, MarketSession
from trading_system.domain.paper_session import (
    append_daily_bars,
    paper_decision_workflow_id,
    previous_trading_session,
    resolve_trading_session,
    transition_deployment_state,
)
from trading_system.domain.paper_trading import evaluate_pre_trade_gates
from trading_system.infrastructure.market_data import FakeMarketDataProvider


def _clock(
    *,
    when: datetime,
    is_open: bool,
    next_open: datetime,
    next_close: datetime,
) -> MarketClock:
    return MarketClock(
        timestamp=when,
        is_open=is_open,
        next_open=next_open,
        next_close=next_close,
    )


def test_transition_deployment_state_activate_and_pause() -> None:
    assert transition_deployment_state("paused", "activate") == "active"
    assert transition_deployment_state("active", "pause") == "paused"
    assert transition_deployment_state("active", "activate") is None
    assert transition_deployment_state("paused", "pause") is None
    with pytest.raises(ValueError, match="invalid transition"):
        transition_deployment_state("retired", "activate")


def test_resolve_trading_session_holiday() -> None:
    when = datetime(2026, 1, 17, 14, 30, tzinfo=UTC)
    clock = _clock(
        when=when,
        is_open=False,
        next_open=datetime(2026, 1, 20, 14, 30, tzinfo=UTC),
        next_close=when,
    )
    resolution = resolve_trading_session(clock=clock, calendar=())
    assert resolution.execution_session == date(2026, 1, 17)
    assert resolution.no_trade_reason == "holiday"


def test_resolve_trading_session_market_closed_after_session() -> None:
    when = datetime(2026, 1, 15, 23, 0, tzinfo=UTC)
    calendar = (
        MarketSession(
            session_date=date(2026, 1, 14),
            open=datetime(2026, 1, 14, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 14, 21, 0, tzinfo=UTC),
        ),
        MarketSession(
            session_date=date(2026, 1, 15),
            open=datetime(2026, 1, 15, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
        ),
    )
    clock = _clock(
        when=when,
        is_open=False,
        next_open=datetime(2026, 1, 16, 14, 30, tzinfo=UTC),
        next_close=datetime(2026, 1, 16, 21, 0, tzinfo=UTC),
    )
    resolution = resolve_trading_session(clock=clock, calendar=calendar)
    assert resolution.no_trade_reason == "market_closed"
    assert resolution.last_completed_session == date(2026, 1, 14)


def test_resolve_trading_session_waits_until_open() -> None:
    when = datetime(2026, 1, 15, 14, 0, tzinfo=UTC)
    calendar = (
        MarketSession(
            session_date=date(2026, 1, 14),
            open=datetime(2026, 1, 14, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 14, 21, 0, tzinfo=UTC),
        ),
        MarketSession(
            session_date=date(2026, 1, 15),
            open=datetime(2026, 1, 15, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
        ),
    )
    clock = _clock(
        when=when,
        is_open=False,
        next_open=datetime(2026, 1, 15, 14, 30, tzinfo=UTC),
        next_close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
    )
    resolution = resolve_trading_session(clock=clock, calendar=calendar)
    assert resolution.no_trade_reason is None
    assert resolution.wait_until is not None


def test_resolve_trading_session_open_returns_last_completed() -> None:
    when = datetime(2026, 1, 16, 15, 0, tzinfo=UTC)
    calendar = (
        MarketSession(
            session_date=date(2026, 1, 15),
            open=datetime(2026, 1, 15, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
        ),
        MarketSession(
            session_date=date(2026, 1, 16),
            open=datetime(2026, 1, 16, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 16, 21, 0, tzinfo=UTC),
        ),
    )
    clock = _clock(
        when=when,
        is_open=True,
        next_open=datetime(2026, 1, 17, 14, 30, tzinfo=UTC),
        next_close=datetime(2026, 1, 16, 21, 0, tzinfo=UTC),
    )
    resolution = resolve_trading_session(clock=clock, calendar=calendar)
    assert resolution.no_trade_reason is None
    assert resolution.execution_session == date(2026, 1, 16)
    assert resolution.last_completed_session == date(2026, 1, 15)


def test_previous_trading_session() -> None:
    calendar = (
        MarketSession(
            session_date=date(2026, 1, 14),
            open=datetime(2026, 1, 14, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 14, 21, 0, tzinfo=UTC),
        ),
        MarketSession(
            session_date=date(2026, 1, 15),
            open=datetime(2026, 1, 15, 14, 30, tzinfo=UTC),
            close=datetime(2026, 1, 15, 21, 0, tzinfo=UTC),
        ),
    )
    assert previous_trading_session(calendar, date(2026, 1, 15)) == date(2026, 1, 14)


def test_append_daily_bars_appends_new_sessions() -> None:
    release_bars = pl.DataFrame(
        {
            "symbol": ["SPY", "SPY"],
            "session_date": [date(2026, 1, 13), date(2026, 1, 14)],
            "open": [100.0, 101.0],
            "high": [101.0, 102.0],
            "low": [99.0, 100.0],
            "close": [100.5, 101.5],
            "volume": [1000, 1100],
        }
    )
    provider = FakeMarketDataProvider(
        pl.DataFrame(
            {
                "symbol": ["SPY"],
                "session_date": [date(2026, 1, 15)],
                "open": [102.0],
                "high": [103.0],
                "low": [101.0],
                "close": [102.5],
                "volume": [1200],
            }
        )
    )
    result = append_daily_bars(
        release_bars,
        provider=provider,
        symbol="SPY",
        release_end_date=date(2026, 1, 14),
        last_completed_session=date(2026, 1, 15),
    )
    assert result.bars.height == 3
    assert result.appended_sessions == (date(2026, 1, 15),)


@pytest.mark.parametrize(
    ("reason", "kwargs"),
    [
        ("paused", {"deployment_state": "paused"}),
        ("market_closed", {"market_open": False}),
        ("no_delta", {"order_qty": None}),
        ("trading_disabled", {"trading_mode": "disabled"}),
        ("release_not_approved", {"release_state": "retired"}),
        ("unresolved_order", {"reconciliation_status": "unresolved_order"}),
        ("position_drift", {"reconciliation_status": "position_drift"}),
        ("spy_not_tradable", {"asset_tradable": False}),
        ("account_blocked", {"account_blocked": True}),
    ],
)
def test_evaluate_pre_trade_gates(reason: str, kwargs: dict[str, object]) -> None:
    defaults = {
        "trading_mode": "paper",
        "deployment_state": "active",
        "release_state": "approved_for_paper",
        "reconciliation_status": "clean",
        "market_open": True,
        "asset_tradable": True,
        "account_blocked": False,
        "order_qty": Decimal("1"),
    }
    defaults.update(kwargs)
    assert evaluate_pre_trade_gates(**defaults) == reason


def test_paper_decision_workflow_id_is_deterministic() -> None:
    deployment_id = "11111111-1111-1111-1111-111111111111"
    session = date(2026, 1, 16)
    assert (
        paper_decision_workflow_id(deployment_id, session)
        == "paper-decision-11111111-1111-1111-1111-111111111111-2026-01-16"
    )
