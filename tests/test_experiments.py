from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import polars as pl
import pytest

from trading_system.domain.experiments import (
    rank_candidates,
    resolve_experiment_windows,
)


def bars(symbol: str = "SPY", count: int = 40) -> pl.DataFrame:
    sessions = [date(2024, 1, 1) + timedelta(days=index) for index in range(count)]
    prices = [100.0 + index for index in range(count)]
    return pl.DataFrame(
        {
            "symbol": [symbol] * count,
            "session_date": sessions,
            "open": prices,
            "high": [value + 1 for value in prices],
            "low": [value - 1 for value in prices],
            "close": prices,
            "volume": [1000] * count,
        }
    )


def test_resolve_experiment_windows() -> None:
    training, test = resolve_experiment_windows(
        bars(),
        training_start=date(2024, 1, 11),
        training_end=date(2024, 1, 15),
        test_start=date(2024, 1, 21),
        test_end=date(2024, 1, 25),
        warmup_bars=5,
    )
    assert training.first_session == date(2024, 1, 11)
    assert training.last_session == date(2024, 1, 15)
    assert training.session_count == 5
    assert test.session_count == 5


def test_resolve_experiment_windows_validates_symbol_sessions_and_warmup() -> None:
    with pytest.raises(ValueError, match="does not contain SPY"):
        resolve_experiment_windows(
            bars("QQQ"),
            training_start=date(2024, 1, 11),
            training_end=date(2024, 1, 15),
            test_start=date(2024, 1, 21),
            test_end=date(2024, 1, 25),
            warmup_bars=5,
        )
    with pytest.raises(ValueError, match="three SPY sessions"):
        resolve_experiment_windows(
            bars(),
            training_start=date(2024, 1, 11),
            training_end=date(2024, 1, 12),
            test_start=date(2024, 1, 21),
            test_end=date(2024, 1, 25),
            warmup_bars=5,
        )
    with pytest.raises(ValueError, match="prior SPY sessions"):
        resolve_experiment_windows(
            bars(),
            training_start=date(2024, 1, 3),
            training_end=date(2024, 1, 10),
            test_start=date(2024, 1, 21),
            test_end=date(2024, 1, 25),
            warmup_bars=5,
        )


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
        "parameters": {
            "short_window": short_window,
            "long_window": long_window,
        },
        "metrics": {
            "strategy": {
                "sharpe": sharpe,
                "max_drawdown": drawdown,
                "turnover": turnover,
            }
        },
    }


def test_rank_candidates_uses_all_deterministic_tie_breakers() -> None:
    values = [
        candidate(5, 20, 100, sharpe=0.9, drawdown=-0.01, turnover=0.1),
        candidate(4, 20, 200, sharpe=1.0, drawdown=-0.2, turnover=0.1),
        candidate(3, 20, 100, sharpe=1.0, drawdown=-0.1, turnover=0.2),
        candidate(2, 30, 100, sharpe=1.0, drawdown=-0.1, turnover=0.1),
        candidate(1, 20, 200, sharpe=1.0, drawdown=-0.1, turnover=0.1),
        candidate(0, 20, 100, sharpe=1.0, drawdown=-0.1, turnover=0.1),
    ]
    assert [item["ordinal"] for item in rank_candidates(values)] == [0, 1, 2, 3, 4, 5]


def test_rank_candidates_rejects_non_finite_metrics() -> None:
    values = [candidate(0, 20, 100, sharpe=float("nan"), drawdown=-0.1, turnover=0.1)]
    with pytest.raises(ValueError, match="must be finite"):
        rank_candidates(values)


def test_rank_candidates_uses_strategy_name_before_parameters() -> None:
    sma = candidate(0, 20, 100, sharpe=1.0, drawdown=-0.1, turnover=0.1)
    sma["strategy_name"] = "sma_trend_v1"
    donchian = {
        "ordinal": 1,
        "strategy_name": "donchian_trend_v1",
        "parameters": {"entry_window": 20, "exit_window": 10},
        "metrics": {
            "strategy": {
                "sharpe": 1.0,
                "max_drawdown": -0.1,
                "turnover": 0.1,
            }
        },
    }
    assert [item["ordinal"] for item in rank_candidates([donchian, sma])] == [1, 0]
