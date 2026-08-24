from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from trading_system.api.schemas import AlpacaDatasetRequest, BacktestRequest


def test_dataset_request_normalizes_symbols() -> None:
    request = AlpacaDatasetRequest(
        symbols=[" spy ", "SPY", "qqq"],
        start_date=date(2020, 1, 1),
        end_date=date(2021, 1, 1),
    )
    assert request.symbols == ["QQQ", "SPY"]


def test_dataset_request_requires_ordered_dates() -> None:
    with pytest.raises(ValidationError, match="end_date"):
        AlpacaDatasetRequest(
            symbols=["SPY"],
            start_date=date(2021, 1, 1),
            end_date=date(2020, 1, 1),
        )


def test_backtest_defaults_and_windows() -> None:
    request = BacktestRequest(dataset_id="65a41406-dc6f-4910-8482-67f069614da6")
    assert request.parameters.short_window == 50
    assert request.slippage_bps == 5
    with pytest.raises(ValidationError, match="long_window"):
        BacktestRequest(
            dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
            parameters={"short_window": 50, "long_window": 20},
        )
