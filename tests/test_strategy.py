from __future__ import annotations

import pytest

from trading_system.domain.strategies import (
    BuiltinStrategyRegistry,
    DonchianTrendStrategy,
    RsiMeanReversionStrategy,
    SmaTrendStrategy,
    candidate_count,
    max_warmup_bars,
    ranking_tiebreak,
)


def test_registry_defaults_and_validation() -> None:
    value = BuiltinStrategyRegistry().build("sma_trend_v1", {})
    assert value == SmaTrendStrategy()
    assert value.warmup_bars == 200
    with pytest.raises(ValueError, match="unsupported"):
        BuiltinStrategyRegistry().build("unknown", {})
    with pytest.raises(ValueError, match="unexpected"):
        BuiltinStrategyRegistry().build("sma_trend_v1", {"unsafe": True})


def test_registry_builds_donchian_and_rsi() -> None:
    donchian = BuiltinStrategyRegistry().build(
        "donchian_trend_v1", {"entry_window": 20, "exit_window": 10}
    )
    assert isinstance(donchian, DonchianTrendStrategy)
    assert donchian.warmup_bars == 20
    rsi = BuiltinStrategyRegistry().build(
        "rsi_mean_reversion_v1", {"period": 14, "oversold": 30, "overbought": 70}
    )
    assert isinstance(rsi, RsiMeanReversionStrategy)
    assert rsi.warmup_bars == 15


def test_expand_strategy_grid_and_counts() -> None:
    sma_grid = {"short_windows": [20, 50], "long_windows": [100, 200]}
    assert candidate_count("sma_trend_v1", sma_grid) == 4
    assert max_warmup_bars("sma_trend_v1", sma_grid) == 200
    donchian_grid = {"entry_windows": [20], "exit_windows": [10, 5]}
    assert candidate_count("donchian_trend_v1", donchian_grid) == 2
    rsi_grid = {
        "periods": [14],
        "oversold_levels": [30],
        "overbought_levels": [70, 80],
    }
    assert candidate_count("rsi_mean_reversion_v1", rsi_grid) == 2


def test_ranking_tiebreak_per_strategy() -> None:
    assert ranking_tiebreak(
        "sma_trend_v1", {"short_window": 20, "long_window": 50}
    ) == (
        20,
        50,
    )
    assert ranking_tiebreak(
        "donchian_trend_v1", {"entry_window": 20, "exit_window": 10}
    ) == (20, 10)
    assert ranking_tiebreak(
        "rsi_mean_reversion_v1", {"period": 14, "oversold": 30, "overbought": 70}
    ) == (14, 30, 70)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"short_window": 0},
        {"short_window": 20, "long_window": 10},
        {"symbol": ""},
    ],
)
def test_strategy_rejects_invalid_configuration(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"positive|exceed|required"):
        SmaTrendStrategy(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"entry_window": 1, "exit_window": 10},
        {"entry_window": 20, "exit_window": 25},
    ],
)
def test_donchian_rejects_invalid_configuration(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"at least|must not exceed|required"):
        DonchianTrendStrategy(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"period": 1, "oversold": 30, "overbought": 70},
        {"period": 14, "oversold": 50, "overbought": 70},
        {"period": 14, "oversold": 30, "overbought": 50},
    ],
)
def test_rsi_rejects_invalid_configuration(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r"at least|between|must be less"):
        RsiMeanReversionStrategy(**kwargs)  # type: ignore[arg-type]
