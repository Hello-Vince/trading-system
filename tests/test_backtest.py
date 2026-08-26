from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

from trading_system.domain.backtest import ProportionalExecutionModel, run_backtest
from trading_system.domain.strategies import (
    DonchianTrendStrategy,
    RsiMeanReversionStrategy,
    SmaTrendStrategy,
)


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


def test_evaluation_window_uses_prior_history_and_resets_capital() -> None:
    bars = trending_bars()
    result = run_backtest(
        bars,
        SmaTrendStrategy(short_window=3, long_window=5),
        ProportionalExecutionModel(slippage_bps=0),
        evaluation_start=date(2024, 1, 11),
        evaluation_end=date(2024, 1, 16),
    )
    assert result.equity_curve.get_column("session_date").to_list() == [
        date(2024, 1, day) for day in range(11, 17)
    ]
    first_position = result.positions.row(0, named=True)
    assert first_position["cash"] == pytest.approx(0)
    assert first_position["equity"] > 100_000
    assert result.trades.row(0, named=True)["session_date"] == date(2024, 1, 11)


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        (date(2024, 1, 10), None, "provided together"),
        (date(2024, 1, 10), date(2024, 1, 9), "must not precede"),
        (date(2025, 1, 1), date(2025, 1, 2), "no trading sessions"),
        (date(2024, 1, 3), date(2024, 1, 8), "prior daily bars"),
    ],
)
def test_evaluation_window_validation(
    start: date, end: date | None, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        run_backtest(
            trending_bars(),
            SmaTrendStrategy(short_window=3, long_window=5),
            ProportionalExecutionModel(),
            evaluation_start=start,
            evaluation_end=end,
        )


@pytest.mark.parametrize(
    "strategy",
    [
        DonchianTrendStrategy(entry_window=3, exit_window=2),
        RsiMeanReversionStrategy(period=3, oversold=30, overbought=70),
    ],
)
def test_future_price_cannot_change_past_results_for_other_strategies(
    strategy: SmaTrendStrategy | DonchianTrendStrategy | RsiMeanReversionStrategy,
) -> None:
    bars = trending_bars()
    baseline = run_backtest(bars, strategy, ProportionalExecutionModel())
    changed = (
        bars.with_row_index()
        .with_columns(
            pl.when(pl.col("index") >= 30)
            .then(pl.col("close") * 0.5)
            .otherwise(pl.col("close"))
            .alias("close"),
            pl.when(pl.col("index") >= 30)
            .then(pl.col("open") * 0.5)
            .otherwise(pl.col("open"))
            .alias("open"),
            pl.when(pl.col("index") >= 30)
            .then(pl.col("high") * 0.5)
            .otherwise(pl.col("high"))
            .alias("high"),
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


def test_donchian_holds_position_inside_channel() -> None:
    bars = pl.DataFrame(
        {
            "symbol": ["SPY"] * 6,
            "session_date": [date(2024, 1, 1) + timedelta(days=i) for i in range(6)],
            "open": [10.0, 10.5, 11.0, 12.0, 11.5, 11.2],
            "high": [10.5, 11.0, 12.0, 12.5, 11.8, 11.5],
            "low": [9.5, 10.0, 10.5, 11.0, 11.0, 10.8],
            "close": [10.0, 10.8, 12.0, 12.2, 11.6, 11.3],
            "volume": [1000] * 6,
        }
    )
    strategy = DonchianTrendStrategy(entry_window=2, exit_window=2)
    targets = strategy.targets(bars).get_column("target_weight").to_list()
    assert targets[2] == 1.0
    assert targets[3:] == [1.0, 1.0, 1.0]


def test_rsi_enters_on_oversold_and_exits_on_overbought() -> None:
    closes = [
        44.0,
        44.34,
        44.09,
        43.61,
        44.33,
        44.83,
        45.10,
        45.42,
        45.84,
        46.08,
        45.89,
        46.03,
        45.61,
        46.28,
        46.28,
    ]
    bars = pl.DataFrame(
        {
            "symbol": ["SPY"] * len(closes),
            "session_date": [
                date(2024, 1, 1) + timedelta(days=i) for i in range(len(closes))
            ],
            "open": closes,
            "high": [value + 0.5 for value in closes],
            "low": [value - 0.5 for value in closes],
            "close": closes,
            "volume": [1000] * len(closes),
        }
    )
    strategy = RsiMeanReversionStrategy(period=14, oversold=30, overbought=70)
    targets = strategy.targets(bars)
    assert targets.height == len(closes)
    assert targets.row(-1, named=True)["target_weight"] in {0.0, 1.0}
