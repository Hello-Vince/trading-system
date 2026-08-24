from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

from trading_system.domain.backtest import ProportionalExecutionModel, run_backtest
from trading_system.domain.strategies import SmaTrendStrategy


def trending_bars(count: int = 40) -> pl.DataFrame:
    start = date(2024, 1, 1)
    closes = [100 + i * 0.5 for i in range(count)]
    return pl.DataFrame(
        {
            "symbol": ["SPY"] * count,
            "session_date": [start + timedelta(days=i) for i in range(count)],
            "open": closes,
            "high": [value + 1 for value in closes],
            "low": [value - 1 for value in closes],
            "close": [value + 0.25 for value in closes],
            "volume": [1000] * count,
        }
    )


def test_next_open_execution_and_metrics() -> None:
    strategy = SmaTrendStrategy(short_window=3, long_window=5)
    result = run_backtest(
        trending_bars(), strategy, ProportionalExecutionModel(slippage_bps=5)
    )
    assert result.summary["strategy"]["trade_count"] == 1
    assert result.trades.row(0, named=True)["session_date"] == date(2024, 1, 6)
    assert result.summary["strategy"]["ending_equity"] > 100_000
    assert result.summary["benchmark"]["trade_count"] == 1
    assert result.equity_curve.height == 35


def test_future_price_cannot_change_past_results() -> None:
    bars = trending_bars()
    strategy = SmaTrendStrategy(short_window=3, long_window=5)
    baseline = run_backtest(bars, strategy, ProportionalExecutionModel())
    changed = (
        bars.with_row_index()
        .with_columns(
            pl.when(pl.col("index") >= 30)
            .then(pl.col("close") * 0.5)
            .otherwise(pl.col("close"))
            .alias("close"),
            pl.when(pl.col("index") >= 30)
            .then(pl.col("low") * 0.4)
            .otherwise(pl.col("low"))
            .alias("low"),
        )
        .drop("index")
    )
    revised = run_backtest(changed, strategy, ProportionalExecutionModel())
    before_change = pl.col("session_date") < date(2024, 1, 31)
    assert baseline.equity_curve.filter(before_change).equals(
        revised.equity_curve.filter(before_change)
    )


def test_reject_insufficient_data_and_bad_cash() -> None:
    strategy = SmaTrendStrategy(short_window=3, long_window=5)
    with pytest.raises(ValueError, match="requires more"):
        run_backtest(trending_bars(5), strategy, ProportionalExecutionModel())
    with pytest.raises(ValueError, match="initial_cash"):
        run_backtest(
            trending_bars(), strategy, ProportionalExecutionModel(), initial_cash=0
        )


def test_execution_cost_validation() -> None:
    with pytest.raises(ValueError, match="negative"):
        ProportionalExecutionModel(slippage_bps=-1)
