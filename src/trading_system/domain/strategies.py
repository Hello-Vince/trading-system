from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import polars as pl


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
        symbol_bars = bars.filter(pl.col("symbol") == self.symbol.upper()).sort(
            "session_date"
        )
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


class BuiltinStrategyRegistry:
    def build(self, name: str, parameters: Mapping[str, object]) -> SmaTrendStrategy:
        if name != "sma_trend_v1":
            raise ValueError(f"unsupported strategy: {name}")
        allowed = {"symbol", "short_window", "long_window"}
        unexpected = set(parameters) - allowed
        if unexpected:
            raise ValueError(f"unexpected strategy parameters: {sorted(unexpected)}")
        short_window = parameters.get("short_window", 50)
        long_window = parameters.get("long_window", 200)
        if not isinstance(short_window, int) or isinstance(short_window, bool):
            raise ValueError("short_window must be an integer")
        if not isinstance(long_window, int) or isinstance(long_window, bool):
            raise ValueError("long_window must be an integer")
        return SmaTrendStrategy(
            symbol=str(parameters.get("symbol", "SPY")).upper(),
            short_window=short_window,
            long_window=long_window,
        )
