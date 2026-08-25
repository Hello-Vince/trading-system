from __future__ import annotations

from datetime import date, timedelta
from itertools import pairwise
from typing import Any

import polars as pl
import pytest

from trading_system.domain.experiments import (
    add_calendar_years,
    compute_combined_oos_metrics,
    iter_walk_forward_folds,
    rank_candidates,
    stitch_out_of_sample_equity,
)


def bars(count: int = 5000, start: date = date(2010, 1, 1)) -> pl.DataFrame:
    sessions = [start + timedelta(days=index) for index in range(count)]
    prices = [100.0 + index * 0.01 for index in range(count)]
    return pl.DataFrame(
        {
            "symbol": ["SPY"] * count,
            "session_date": sessions,
            "open": prices,
            "high": [value + 1 for value in prices],
            "low": [value - 1 for value in prices],
            "close": prices,
            "volume": [1000] * count,
        }
    )


def test_iter_walk_forward_folds_expanding_boundaries() -> None:
    folds = iter_walk_forward_folds(
        start_date=date(2010, 1, 1),
        end_date=date(2025, 12, 31),
        initial_training_years=5,
        test_years=1,
        step_years=1,
    )
    assert len(folds) == 11
    assert folds[0].train_start == date(2010, 1, 1)
    assert folds[0].train_end == date(2014, 12, 31)
    assert folds[0].test_start == date(2015, 1, 1)
    assert folds[0].test_end == date(2015, 12, 31)
    assert folds[1].train_start == date(2010, 1, 1)
    assert folds[1].train_end == date(2015, 12, 31)
    assert folds[1].test_start == date(2016, 1, 1)
    assert folds[-1].test_end == date(2025, 12, 31)


def test_iter_walk_forward_folds_rejects_partial_final_fold() -> None:
    folds = iter_walk_forward_folds(
        start_date=date(2010, 1, 1),
        end_date=date(2025, 6, 30),
        initial_training_years=5,
        test_years=1,
        step_years=1,
    )
    assert folds[-1].test_end <= date(2025, 6, 30)
    assert all(
        add_calendar_years(fold.test_start, 1) - timedelta(days=1) == fold.test_end
        for fold in folds
    )


def test_iter_walk_forward_folds_non_overlapping_tests() -> None:
    folds = iter_walk_forward_folds(
        start_date=date(2010, 1, 1),
        end_date=date(2025, 12, 31),
        initial_training_years=5,
        test_years=1,
        step_years=1,
    )
    for left, right in pairwise(folds):
        assert left.test_end < right.test_start


def test_stitch_out_of_sample_equity_rebases_each_fold() -> None:
    initial_cash = 100_000.0
    fold_one = pl.DataFrame(
        {
            "session_date": [date(2015, 1, 2), date(2015, 1, 3)],
            "strategy_equity": [100_000.0, 110_000.0],
            "benchmark_equity": [100_000.0, 105_000.0],
        }
    )
    fold_two = pl.DataFrame(
        {
            "session_date": [date(2016, 1, 2), date(2016, 1, 3)],
            "strategy_equity": [100_000.0, 120_000.0],
            "benchmark_equity": [100_000.0, 108_000.0],
        }
    )
    stitched = stitch_out_of_sample_equity(
        [fold_one, fold_two], initial_cash=initial_cash
    )
    assert stitched.height == 4
    assert stitched.row(1, named=True)["strategy_equity"] == pytest.approx(110_000.0)
    assert stitched.row(2, named=True)["strategy_equity"] == pytest.approx(110_000.0)
    assert stitched.row(3, named=True)["strategy_equity"] == pytest.approx(132_000.0)


def test_compute_combined_oos_metrics_uses_stitched_returns() -> None:
    initial_cash = 100_000.0
    fold_one = pl.DataFrame(
        {
            "session_date": [date(2015, 1, 2), date(2015, 1, 3)],
            "strategy_equity": [100_000.0, 110_000.0],
            "benchmark_equity": [100_000.0, 105_000.0],
        }
    )
    fold_two = pl.DataFrame(
        {
            "session_date": [date(2016, 1, 2), date(2016, 1, 3)],
            "strategy_equity": [100_000.0, 120_000.0],
            "benchmark_equity": [100_000.0, 108_000.0],
        }
    )
    trades = pl.DataFrame(
        {
            "session_date": [date(2015, 1, 2)],
            "side": ["buy"],
            "quantity": [1.0],
            "fill_price": [100.0],
            "notional": [100_000.0],
            "commission": [0.0],
        }
    )
    combined = compute_combined_oos_metrics(
        [fold_one, fold_two],
        [trades, trades],
        [[1.0, 1.0], [1.0, 1.0]],
        initial_cash=initial_cash,
    )
    assert combined["strategy"]["ending_equity"] == pytest.approx(132_000.0)
    assert combined["strategy"]["total_return"] == pytest.approx(0.32)


def candidate(
    ordinal: int,
    short_window: int,
    long_window: int,
    *,
    sharpe: float,
    drawdown: float,
    turnover: float,
) -> dict[str, Any]:
    return {
        "ordinal": ordinal,
        "parameters": {"short_window": short_window, "long_window": long_window},
        "metrics": {
            "strategy": {
                "sharpe": sharpe,
                "max_drawdown": drawdown,
                "turnover": turnover,
            }
        },
    }


def test_rank_candidates_per_fold_is_deterministic() -> None:
    values = [
        candidate(1, 20, 200, sharpe=1.0, drawdown=-0.1, turnover=0.1),
        candidate(0, 20, 100, sharpe=1.0, drawdown=-0.1, turnover=0.1),
    ]
    assert [item["ordinal"] for item in rank_candidates(values)] == [0, 1]
