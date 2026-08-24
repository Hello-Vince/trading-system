from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Protocol

import polars as pl


@dataclass(frozen=True, slots=True)
class MarketDataRequest:
    symbols: tuple[str, ...]
    start_date: date
    end_date: date
    feed: str = "iex"
    adjustment: str = "all"


class MarketDataProvider(Protocol):
    def fetch_daily_bars(self, request: MarketDataRequest) -> pl.DataFrame: ...


class Strategy(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str: ...

    @property
    def warmup_bars(self) -> int: ...

    def targets(self, bars: pl.DataFrame) -> pl.DataFrame: ...


class ExecutionModel(Protocol):
    def buy_price(self, market_open: float) -> float: ...

    def sell_price(self, market_open: float) -> float: ...

    def commission(self, notional: float) -> float: ...


class ArtifactStore(Protocol):
    def put_bytes(
        self, key: str, data: bytes, content_type: str = "application/octet-stream"
    ) -> None: ...

    def get_bytes(self, key: str) -> bytes: ...

    def iter_bytes(
        self, key: str, chunk_size: int = 1024 * 1024
    ) -> Iterator[bytes]: ...

    def exists(self, key: str) -> bool: ...


class StrategyRegistry(Protocol):
    def build(self, name: str, parameters: Mapping[str, object]) -> Strategy: ...
