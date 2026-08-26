from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from trading_system.api.schemas import (
    AlpacaDatasetRequest,
    BacktestRequest,
    ExperimentRequest,
    StrategyReleaseRequest,
)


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
    assert request.parameters["short_window"] == 50
    assert request.parameters["long_window"] == 200
    assert request.slippage_bps == 5
    with pytest.raises(ValidationError, match="long_window"):
        BacktestRequest(
            dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
            parameters={"short_window": 50, "long_window": 20},
        )


def test_backtest_accepts_donchian_and_rsi() -> None:
    donchian = BacktestRequest(
        dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
        strategy="donchian_trend_v1",
        parameters={"entry_window": 20, "exit_window": 10},
    )
    assert donchian.parameters["entry_window"] == 20
    rsi = BacktestRequest(
        dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
        strategy="rsi_mean_reversion_v1",
        parameters={"period": 14, "oversold": 30, "overbought": 70},
    )
    assert rsi.parameters["period"] == 14


def test_experiment_request_normalizes_grid() -> None:
    request = ExperimentRequest(
        dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
        parameter_grid={
            "short_windows": [50, 20, 20],
            "long_windows": [200, 100, 200],
        },
        training_window={"start_date": "2010-01-01", "end_date": "2018-12-31"},
        test_window={"start_date": "2019-01-01", "end_date": "2024-12-31"},
    )
    assert request.parameter_grid["short_windows"] == [20, 50]
    assert request.parameter_grid["long_windows"] == [100, 200]
    assert request.symbol == "SPY"
    assert request.selection_metric == "sharpe"


@pytest.mark.parametrize(
    ("grid", "training", "test", "message"),
    [
        (
            {"short_windows": [100], "long_windows": [50]},
            {"start_date": "2010-01-01", "end_date": "2018-12-31"},
            {"start_date": "2019-01-01", "end_date": "2024-12-31"},
            "short window",
        ),
        (
            {"short_windows": list(range(1, 12)), "long_windows": list(range(20, 30))},
            {"start_date": "2010-01-01", "end_date": "2018-12-31"},
            {"start_date": "2019-01-01", "end_date": "2024-12-31"},
            "100 candidates",
        ),
        (
            {"short_windows": [20], "long_windows": [100]},
            {"start_date": "2010-01-01", "end_date": "2020-01-01"},
            {"start_date": "2019-01-01", "end_date": "2024-12-31"},
            "must not overlap",
        ),
    ],
)
def test_experiment_request_validation(
    grid: dict[str, object],
    training: dict[str, str],
    test: dict[str, str],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperimentRequest(
            dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
            parameter_grid=grid,
            training_window=training,
            test_window=test,
        )


def test_walk_forward_request_parses() -> None:
    request = ExperimentRequest(
        dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
        parameter_grid={"short_windows": [20, 50], "long_windows": [150, 200]},
        validation={
            "mode": "walk_forward",
            "start_date": "2010-01-01",
            "end_date": "2025-12-31",
            "initial_training_years": 5,
            "test_years": 1,
            "step_years": 1,
            "training_mode": "expanding",
        },
    )
    assert request.validation is not None
    assert request.training_window is None
    assert request.test_window is None


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (
            {
                "dataset_id": "65a41406-dc6f-4910-8482-67f069614da6",
                "parameter_grid": {"short_windows": [20], "long_windows": [100]},
            },
            "provide exactly one",
        ),
        (
            {
                "dataset_id": "65a41406-dc6f-4910-8482-67f069614da6",
                "parameter_grid": {"short_windows": [20], "long_windows": [100]},
                "training_window": {
                    "start_date": "2010-01-01",
                    "end_date": "2018-12-31",
                },
                "test_window": {"start_date": "2019-01-01", "end_date": "2024-12-31"},
                "validation": {
                    "mode": "walk_forward",
                    "start_date": "2010-01-01",
                    "end_date": "2025-12-31",
                    "initial_training_years": 5,
                    "test_years": 1,
                    "step_years": 1,
                    "training_mode": "expanding",
                },
            },
            "provide exactly one",
        ),
        (
            {
                "dataset_id": "65a41406-dc6f-4910-8482-67f069614da6",
                "parameter_grid": {"short_windows": [20], "long_windows": [100]},
                "validation": {
                    "mode": "walk_forward",
                    "start_date": "2010-01-01",
                    "end_date": "2011-01-01",
                    "initial_training_years": 5,
                    "test_years": 1,
                    "step_years": 1,
                    "training_mode": "expanding",
                },
            },
            "too short",
        ),
        (
            {
                "dataset_id": "65a41406-dc6f-4910-8482-67f069614da6",
                "parameter_grid": {"short_windows": [20], "long_windows": [100]},
                "validation": {
                    "mode": "walk_forward",
                    "start_date": "2010-01-01",
                    "end_date": "2025-12-31",
                    "initial_training_years": 5,
                    "test_years": 2,
                    "step_years": 1,
                    "training_mode": "expanding",
                },
            },
            "step_years",
        ),
    ],
)
def test_walk_forward_request_validation(
    payload: dict[str, object], message: str
) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperimentRequest.model_validate(payload)


def test_walk_forward_request_rejects_more_than_500_runs() -> None:
    with pytest.raises(ValidationError, match="500"):
        ExperimentRequest(
            dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
            parameter_grid={
                "short_windows": list(range(1, 11)),
                "long_windows": list(range(20, 30)),
            },
            validation={
                "mode": "walk_forward",
                "start_date": "2010-01-01",
                "end_date": "2025-12-31",
                "initial_training_years": 1,
                "test_years": 1,
                "step_years": 1,
                "training_mode": "expanding",
            },
        )


def test_experiment_request_rejects_strategy_grid_mismatch() -> None:
    with pytest.raises(ValidationError):
        ExperimentRequest(
            dataset_id="65a41406-dc6f-4910-8482-67f069614da6",
            strategy="donchian_trend_v1",
            parameter_grid={"short_windows": [20], "long_windows": [100]},
            training_window={"start_date": "2010-01-01", "end_date": "2018-12-31"},
            test_window={"start_date": "2019-01-01", "end_date": "2024-12-31"},
        )


def test_strategy_release_request_requires_fold_and_ordinal() -> None:
    request = StrategyReleaseRequest(
        experiment_id="65a41406-dc6f-4910-8482-67f069614da6",
        fold_number=1,
        candidate_ordinal=0,
    )
    assert request.fold_number == 1
    assert request.candidate_ordinal == 0
    with pytest.raises(ValidationError):
        StrategyReleaseRequest(
            experiment_id="65a41406-dc6f-4910-8482-67f069614da6",
            fold_number=0,
            candidate_ordinal=0,
        )
    with pytest.raises(ValidationError):
        StrategyReleaseRequest(
            experiment_id="65a41406-dc6f-4910-8482-67f069614da6",
            fold_number=1,
            candidate_ordinal=-1,
        )


def test_strategy_release_request_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        StrategyReleaseRequest.model_validate(
            {
                "experiment_id": "65a41406-dc6f-4910-8482-67f069614da6",
                "fold_number": 1,
                "candidate_ordinal": 0,
                "parameters": {"short_window": 20, "long_window": 50},
            }
        )
