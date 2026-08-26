from __future__ import annotations

from datetime import UTC, datetime, time
from typing import cast

import polars as pl
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.models import BarSet
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

from trading_system.config import Settings
from trading_system.domain.data import normalize_bars
from trading_system.domain.interfaces import MarketDataRequest


class AlpacaMarketDataProvider:
    def __init__(self, api_key: str, secret_key: str) -> None:
        if not api_key or not secret_key:
            raise ValueError("Alpaca credentials are not configured")
        self.client = StockHistoricalDataClient(api_key, secret_key)

    def fetch_daily_bars(self, request: MarketDataRequest) -> pl.DataFrame:
        adjustment = Adjustment(request.adjustment)
        feed = DataFeed(request.feed)
        response = cast(
            BarSet,
            self.client.get_stock_bars(
                StockBarsRequest(
                    symbol_or_symbols=list(request.symbols),
                    timeframe=TimeFrame.Day,
                    start=datetime.combine(request.start_date, time.min, tzinfo=UTC),
                    end=datetime.combine(request.end_date, time.max, tzinfo=UTC),
                    adjustment=adjustment,
                    feed=feed,
                )
            ),
        )
        rows: list[dict[str, object]] = []
        for symbol in request.symbols:
            rows.extend(
                [
                    {
                        "symbol": symbol,
                        "session_date": bar.timestamp.date(),
                        "open": bar.open,
                        "high": bar.high,
                        "low": bar.low,
                        "close": bar.close,
                        "volume": int(bar.volume),
                    }
                    for bar in response.data.get(symbol, [])
                ]
            )
        return normalize_bars(pl.DataFrame(rows))


class FakeMarketDataProvider:
    def __init__(
        self, bars: pl.DataFrame, *, crash_on_fetch_call: int | None = None
    ) -> None:
        self._bars = normalize_bars(bars)
        self._crash_on_fetch_call = crash_on_fetch_call
        self.fetch_count = 0

    def fetch_daily_bars(self, request: MarketDataRequest) -> pl.DataFrame:
        self.fetch_count += 1
        if (
            self._crash_on_fetch_call is not None
            and self.fetch_count == self._crash_on_fetch_call
        ):
            raise RuntimeError("injected crash")
        frame = self._bars.filter(
            (pl.col("symbol").is_in([symbol.upper() for symbol in request.symbols]))
            & (pl.col("session_date") >= request.start_date)
            & (pl.col("session_date") <= request.end_date)
        )
        return normalize_bars(frame.sort("session_date"))


def build_market_data_provider(settings: Settings) -> AlpacaMarketDataProvider | None:
    key = settings.alpaca_api_key.get_secret_value() if settings.alpaca_api_key else ""
    secret = (
        settings.alpaca_secret_key.get_secret_value()
        if settings.alpaca_secret_key
        else ""
    )
    if not key or not secret:
        return None
    return AlpacaMarketDataProvider(key, secret)
