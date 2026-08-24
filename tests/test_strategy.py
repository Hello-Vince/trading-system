from __future__ import annotations

import pytest

from trading_system.domain.strategies import (
    BuiltinStrategyRegistry,
    SmaTrendStrategy,
)


def test_registry_defaults_and_validation() -> None:
    value = BuiltinStrategyRegistry().build("sma_trend_v1", {})
    assert value == SmaTrendStrategy()
    assert value.warmup_bars == 200
    with pytest.raises(ValueError, match="unsupported"):
        BuiltinStrategyRegistry().build("unknown", {})
    with pytest.raises(ValueError, match="unexpected"):
        BuiltinStrategyRegistry().build("sma_trend_v1", {"unsafe": True})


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
