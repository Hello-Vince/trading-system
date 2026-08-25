from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

import polars as pl

from trading_system.domain.data import normalize_bars


@dataclass(frozen=True, slots=True)
class ResolvedWindow:
    requested_start: date
    requested_end: date
    first_session: date
    last_session: date
    session_count: int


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


def rank_candidates(candidates: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    def key(candidate: Mapping[str, Any]) -> tuple[float, float, float, int, int]:
        parameters = candidate["parameters"]
        metrics = candidate["metrics"]["strategy"]
        sharpe = float(metrics["sharpe"])
        drawdown = float(metrics["max_drawdown"])
        turnover = float(metrics["turnover"])
        if not all(math.isfinite(value) for value in (sharpe, drawdown, turnover)):
            raise ValueError("candidate ranking metrics must be finite")
        return (
            -sharpe,
            abs(drawdown),
            turnover,
            int(parameters["short_window"]),
            int(parameters["long_window"]),
        )

    return sorted(candidates, key=key)
