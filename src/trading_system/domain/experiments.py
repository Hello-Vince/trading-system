from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

import polars as pl

from trading_system.domain.backtest import compute_metrics
from trading_system.domain.data import normalize_bars


@dataclass(frozen=True, slots=True)
class ResolvedWindow:
    requested_start: date
    requested_end: date
    first_session: date
    last_session: date
    session_count: int


@dataclass(frozen=True, slots=True)
class WalkForwardFold:
    fold_number: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date


@dataclass(frozen=True, slots=True)
class ResolvedFold:
    fold_number: int
    training: ResolvedWindow
    test: ResolvedWindow


def add_calendar_years(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


def iter_walk_forward_folds(
    *,
    start_date: date,
    end_date: date,
    initial_training_years: int,
    test_years: int,
    step_years: int,
) -> list[WalkForwardFold]:
    folds: list[WalkForwardFold] = []
    index = 0
    while True:
        train_start = start_date
        train_end = add_calendar_years(
            start_date, initial_training_years + index * step_years
        ) - timedelta(days=1)
        test_start = train_end + timedelta(days=1)
        test_end = add_calendar_years(test_start, test_years) - timedelta(days=1)
        if test_end > end_date:
            break
        folds.append(
            WalkForwardFold(
                fold_number=index + 1,
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
            )
        )
        index += 1
    return folds


def resolve_experiment_windows(
    bars: pl.DataFrame,
    *,
    training_start: date,
    training_end: date,
    test_start: date,
    test_end: date,
    warmup_bars: int,
) -> tuple[ResolvedWindow, ResolvedWindow]:
    normalized = normalize_bars(bars).filter(pl.col("symbol") == "SPY")
    if normalized.is_empty():
        raise ValueError("dataset does not contain SPY")
    sessions: list[date] = normalized.get_column("session_date").to_list()

    def resolve(start: date, end: date, name: str) -> ResolvedWindow:
        first = bisect_left(sessions, start)
        after_last = bisect_right(sessions, end)
        count = after_last - first
        if count < 3:
            raise ValueError(f"{name} window must contain at least three SPY sessions")
        if first < warmup_bars:
            raise ValueError(
                f"{name} window requires at least {warmup_bars} prior SPY sessions"
            )
        return ResolvedWindow(
            requested_start=start,
            requested_end=end,
            first_session=sessions[first],
            last_session=sessions[after_last - 1],
            session_count=count,
        )

    return (
        resolve(training_start, training_end, "training"),
        resolve(test_start, test_end, "test"),
    )


def resolve_walk_forward_folds(
    bars: pl.DataFrame,
    *,
    start_date: date,
    end_date: date,
    initial_training_years: int,
    test_years: int,
    step_years: int,
    warmup_bars: int,
) -> list[ResolvedFold]:
    requested = iter_walk_forward_folds(
        start_date=start_date,
        end_date=end_date,
        initial_training_years=initial_training_years,
        test_years=test_years,
        step_years=step_years,
    )
    if not requested:
        raise ValueError(
            "validation horizon is too short for at least one complete fold"
        )
    resolved: list[ResolvedFold] = []
    for fold in requested:
        training, test = resolve_experiment_windows(
            bars,
            training_start=fold.train_start,
            training_end=fold.train_end,
            test_start=fold.test_start,
            test_end=fold.test_end,
            warmup_bars=warmup_bars,
        )
        resolved.append(
            ResolvedFold(
                fold_number=fold.fold_number,
                training=training,
                test=test,
            )
        )
    return resolved


def rank_candidates(candidates: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    from trading_system.domain.strategies import ranking_tiebreak

    def key(
        candidate: Mapping[str, Any],
    ) -> tuple[float, float, float, str, tuple[Any, ...]]:
        parameters = candidate["parameters"]
        metrics = candidate["metrics"]["strategy"]
        sharpe = float(metrics["sharpe"])
        drawdown = float(metrics["max_drawdown"])
        turnover = float(metrics["turnover"])
        if not all(math.isfinite(value) for value in (sharpe, drawdown, turnover)):
            raise ValueError("candidate ranking metrics must be finite")
        strategy_name = str(candidate.get("strategy_name", "sma_trend_v1"))
        return (
            -sharpe,
            abs(drawdown),
            turnover,
            strategy_name,
            ranking_tiebreak(strategy_name, parameters),
        )

    return sorted(candidates, key=key)


def stitch_out_of_sample_equity(
    fold_equity_curves: Sequence[pl.DataFrame],
    *,
    initial_cash: float,
) -> pl.DataFrame:
    if not fold_equity_curves:
        raise ValueError("at least one fold equity curve is required")
    rows: list[dict[str, Any]] = []
    scale = 1.0
    for fold_number, curve in enumerate(fold_equity_curves, start=1):
        rows.extend(
            {
                "session_date": row["session_date"],
                "strategy_equity": float(row["strategy_equity"]) * scale,
                "benchmark_equity": float(row["benchmark_equity"]) * scale,
                "fold_number": fold_number,
            }
            for row in curve.iter_rows(named=True)
        )
        ending = float(curve.row(-1, named=True)["strategy_equity"]) * scale
        scale = ending / initial_cash
    return pl.DataFrame(rows)


def compute_combined_oos_metrics(
    fold_equity_curves: Sequence[pl.DataFrame],
    fold_strategy_trades: Sequence[pl.DataFrame],
    fold_strategy_exposures: Sequence[list[float]],
    *,
    initial_cash: float,
) -> dict[str, dict[str, float | int]]:
    stitched = stitch_out_of_sample_equity(
        fold_equity_curves, initial_cash=initial_cash
    )
    strategy_equities = stitched.get_column("strategy_equity").to_list()
    benchmark_equities = stitched.get_column("benchmark_equity").to_list()
    scale = 1.0
    trade_notionals: list[float] = []
    exposures: list[float] = []
    benchmark_trades: list[float] = []
    benchmark_exposures: list[float] = []
    for curve, trades, strategy_exposure in zip(
        fold_equity_curves,
        fold_strategy_trades,
        fold_strategy_exposures,
        strict=True,
    ):
        trade_notionals.extend(
            float(row["notional"]) * scale for row in trades.iter_rows(named=True)
        )
        exposures.extend(strategy_exposure)
        benchmark_trades.append(initial_cash * scale)
        benchmark_exposures.extend([1.0] * curve.height)
        ending = float(curve.row(-1, named=True)["strategy_equity"]) * scale
        scale = ending / initial_cash
    return {
        "strategy": compute_metrics(
            strategy_equities,
            initial_cash=initial_cash,
            trade_notionals=trade_notionals,
            exposures=exposures,
        ),
        "benchmark": compute_metrics(
            benchmark_equities,
            initial_cash=initial_cash,
            trade_notionals=benchmark_trades,
            exposures=benchmark_exposures,
        ),
    }
