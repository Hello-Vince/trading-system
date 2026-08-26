from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from typing import Any

import polars as pl

from trading_system.domain.interfaces import Strategy

SUPPORTED_STRATEGIES = (
    "sma_trend_v1",
    "donchian_trend_v1",
    "rsi_mean_reversion_v1",
)


def _require_int(value: object, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    return value


def _require_symbol(parameters: Mapping[str, object]) -> str:
    symbol = str(parameters.get("symbol", "SPY")).upper()
    if not symbol.strip():
        raise ValueError("symbol is required")
    return symbol


def _symbol_bars(bars: pl.DataFrame, symbol: str) -> pl.DataFrame:
    return bars.filter(pl.col("symbol") == symbol.upper()).sort("session_date")


def _apply_stateful_target(
    *,
    enter_long: list[bool | None],
    exit_cash: list[bool | None],
) -> list[float]:
    targets: list[float] = []
    state = 0.0
    for enter, exit_ in zip(enter_long, exit_cash, strict=True):
        if enter is None or exit_ is None:
            targets.append(0.0)
            continue
        if enter and exit_:
            state = 0.0
        elif enter:
            state = 1.0
        elif exit_:
            state = 0.0
        targets.append(state)
    return targets


def _wilder_rsi(closes: Sequence[float], period: int) -> list[float | None]:
    if len(closes) < period + 1:
        return [None] * len(closes)
    gains: list[float] = []
    losses: list[float] = []
    for index in range(1, period + 1):
        change = closes[index] - closes[index - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    values: list[float | None] = [None] * period
    if avg_loss == 0:
        values.append(100.0)
    else:
        rs = avg_gain / avg_loss
        values.append(100.0 - (100.0 / (1.0 + rs)))
    for index in range(period + 1, len(closes)):
        change = closes[index] - closes[index - 1]
        gain = max(change, 0.0)
        loss = max(-change, 0.0)
        avg_gain = ((avg_gain * (period - 1)) + gain) / period
        avg_loss = ((avg_loss * (period - 1)) + loss) / period
        if avg_loss == 0:
            values.append(100.0)
        else:
            rs = avg_gain / avg_loss
            values.append(100.0 - (100.0 / (1.0 + rs)))
    return values


@dataclass(frozen=True, slots=True)
class SmaTrendStrategy:
    symbol: str = "SPY"
    short_window: int = 50
    long_window: int = 200
    name: str = "sma_trend"
    version: str = "v1"

    def __post_init__(self) -> None:
        if self.short_window <= 0:
            raise ValueError("short_window must be positive")
        if self.long_window <= self.short_window:
            raise ValueError("long_window must exceed short_window")
        if not self.symbol.strip():
            raise ValueError("symbol is required")

    @property
    def warmup_bars(self) -> int:
        return self.long_window

    def targets(self, bars: pl.DataFrame) -> pl.DataFrame:
        symbol_bars = _symbol_bars(bars, self.symbol)
        return symbol_bars.select(
            "symbol",
            "session_date",
            "open",
            "close",
            pl.col("close")
            .rolling_mean(window_size=self.short_window)
            .alias("short_sma"),
            pl.col("close")
            .rolling_mean(window_size=self.long_window)
            .alias("long_sma"),
        ).with_columns(
            (pl.col("short_sma") > pl.col("long_sma"))
            .fill_null(False)
            .cast(pl.Float64)
            .alias("target_weight")
        )


@dataclass(frozen=True, slots=True)
class DonchianTrendStrategy:
    symbol: str = "SPY"
    entry_window: int = 20
    exit_window: int = 10
    name: str = "donchian_trend"
    version: str = "v1"

    def __post_init__(self) -> None:
        if self.entry_window < 2:
            raise ValueError("entry_window must be at least 2")
        if self.exit_window < 2:
            raise ValueError("exit_window must be at least 2")
        if self.exit_window > self.entry_window:
            raise ValueError("exit_window must not exceed entry_window")
        if not self.symbol.strip():
            raise ValueError("symbol is required")

    @property
    def warmup_bars(self) -> int:
        return max(self.entry_window, self.exit_window)

    def targets(self, bars: pl.DataFrame) -> pl.DataFrame:
        symbol_bars = _symbol_bars(bars, self.symbol)
        frame = symbol_bars.select(
            "symbol",
            "session_date",
            "open",
            "close",
            "high",
            "low",
            pl.col("high")
            .rolling_max(window_size=self.entry_window)
            .alias("upper_channel"),
            pl.col("low")
            .rolling_min(window_size=self.exit_window)
            .alias("lower_channel"),
        )
        rows = frame.to_dicts()
        enter_long = [
            None
            if row["upper_channel"] is None
            else float(row["close"]) >= float(row["upper_channel"])
            for row in rows
        ]
        exit_cash = [
            None
            if row["lower_channel"] is None
            else float(row["close"]) <= float(row["lower_channel"])
            for row in rows
        ]
        return frame.select("symbol", "session_date", "open", "close").with_columns(
            pl.Series(
                "target_weight",
                _apply_stateful_target(enter_long=enter_long, exit_cash=exit_cash),
            )
        )


@dataclass(frozen=True, slots=True)
class RsiMeanReversionStrategy:
    symbol: str = "SPY"
    period: int = 14
    oversold: int = 30
    overbought: int = 70
    name: str = "rsi_mean_reversion"
    version: str = "v1"

    def __post_init__(self) -> None:
        if self.period < 2:
            raise ValueError("period must be at least 2")
        if self.oversold < 1 or self.oversold > 49:
            raise ValueError("oversold must be between 1 and 49")
        if self.overbought < 51 or self.overbought > 99:
            raise ValueError("overbought must be between 51 and 99")
        if self.oversold >= self.overbought:
            raise ValueError("oversold must be less than overbought")
        if not self.symbol.strip():
            raise ValueError("symbol is required")

    @property
    def warmup_bars(self) -> int:
        return self.period + 1

    def targets(self, bars: pl.DataFrame) -> pl.DataFrame:
        symbol_bars = _symbol_bars(bars, self.symbol)
        closes = [float(value) for value in symbol_bars.get_column("close").to_list()]
        rsi_values = _wilder_rsi(closes, self.period)
        enter_long = [
            None if value is None else value <= self.oversold for value in rsi_values
        ]
        exit_cash = [
            None if value is None else value >= self.overbought for value in rsi_values
        ]
        return symbol_bars.select(
            "symbol", "session_date", "open", "close"
        ).with_columns(
            pl.Series(
                "target_weight",
                _apply_stateful_target(enter_long=enter_long, exit_cash=exit_cash),
            )
        )


def candidate_count(strategy_name: str, grid: Mapping[str, Any]) -> int:
    return len(expand_strategy_grid(strategy_name, grid))


def max_warmup_bars(strategy_name: str, grid: Mapping[str, Any]) -> int:
    candidates = expand_strategy_grid(strategy_name, grid)
    if not candidates:
        raise ValueError("parameter grid cannot be empty")
    registry = BuiltinStrategyRegistry()
    return max(
        registry.build(strategy_name, parameters).warmup_bars
        for parameters in candidates
    )


def ranking_tiebreak(
    strategy_name: str, parameters: Mapping[str, Any]
) -> tuple[Any, ...]:
    if strategy_name == "sma_trend_v1":
        return (int(parameters["short_window"]), int(parameters["long_window"]))
    if strategy_name == "donchian_trend_v1":
        return (int(parameters["entry_window"]), int(parameters["exit_window"]))
    if strategy_name == "rsi_mean_reversion_v1":
        return (
            int(parameters["period"]),
            int(parameters["oversold"]),
            int(parameters["overbought"]),
        )
    raise ValueError(f"unsupported strategy: {strategy_name}")


def selection_frequency_key(strategy_name: str, parameters: Mapping[str, Any]) -> str:
    payload = {"strategy": strategy_name, **dict(parameters)}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def expand_strategy_grid(
    strategy_name: str, grid: Mapping[str, Any]
) -> list[dict[str, Any]]:
    if strategy_name == "sma_trend_v1":
        short_windows = sorted({int(value) for value in grid["short_windows"]})
        long_windows = sorted({int(value) for value in grid["long_windows"]})
        return [
            {"symbol": "SPY", "short_window": short, "long_window": long}
            for short, long in product(short_windows, long_windows)
            if short < long
        ]
    if strategy_name == "donchian_trend_v1":
        entry_windows = sorted({int(value) for value in grid["entry_windows"]})
        exit_windows = sorted({int(value) for value in grid["exit_windows"]})
        return [
            {"symbol": "SPY", "entry_window": entry, "exit_window": exit_}
            for entry, exit_ in product(entry_windows, exit_windows)
            if exit_ <= entry
        ]
    if strategy_name == "rsi_mean_reversion_v1":
        periods = sorted({int(value) for value in grid["periods"]})
        oversold_levels = sorted({int(value) for value in grid["oversold_levels"]})
        overbought_levels = sorted({int(value) for value in grid["overbought_levels"]})
        return [
            {
                "symbol": "SPY",
                "period": period,
                "oversold": oversold,
                "overbought": overbought,
            }
            for period, oversold, overbought in product(
                periods, oversold_levels, overbought_levels
            )
            if oversold < overbought
        ]
    raise ValueError(f"unsupported strategy: {strategy_name}")


class BuiltinStrategyRegistry:
    def build(self, name: str, parameters: Mapping[str, object]) -> Strategy:
        if name == "sma_trend_v1":
            return self._build_sma(parameters)
        if name == "donchian_trend_v1":
            return self._build_donchian(parameters)
        if name == "rsi_mean_reversion_v1":
            return self._build_rsi(parameters)
        raise ValueError(f"unsupported strategy: {name}")

    def _build_sma(self, parameters: Mapping[str, object]) -> SmaTrendStrategy:
        allowed = {"symbol", "short_window", "long_window"}
        unexpected = set(parameters) - allowed
        if unexpected:
            raise ValueError(f"unexpected strategy parameters: {sorted(unexpected)}")
        return SmaTrendStrategy(
            symbol=_require_symbol(parameters),
            short_window=_require_int(
                parameters.get("short_window", 50), "short_window"
            ),
            long_window=_require_int(parameters.get("long_window", 200), "long_window"),
        )

    def _build_donchian(
        self, parameters: Mapping[str, object]
    ) -> DonchianTrendStrategy:
        allowed = {"symbol", "entry_window", "exit_window"}
        unexpected = set(parameters) - allowed
        if unexpected:
            raise ValueError(f"unexpected strategy parameters: {sorted(unexpected)}")
        return DonchianTrendStrategy(
            symbol=_require_symbol(parameters),
            entry_window=_require_int(
                parameters.get("entry_window", 20), "entry_window"
            ),
            exit_window=_require_int(parameters.get("exit_window", 10), "exit_window"),
        )

    def _build_rsi(self, parameters: Mapping[str, object]) -> RsiMeanReversionStrategy:
        allowed = {"symbol", "period", "oversold", "overbought"}
        unexpected = set(parameters) - allowed
        if unexpected:
            raise ValueError(f"unexpected strategy parameters: {sorted(unexpected)}")
        return RsiMeanReversionStrategy(
            symbol=_require_symbol(parameters),
            period=_require_int(parameters.get("period", 14), "period"),
            oversold=_require_int(parameters.get("oversold", 30), "oversold"),
            overbought=_require_int(parameters.get("overbought", 70), "overbought"),
        )
