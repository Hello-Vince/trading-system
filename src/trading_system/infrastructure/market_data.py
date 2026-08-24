from __future__ import annotations

from datetime import UTC, datetime, time
from typing import cast

import polars as pl
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.models import BarSet
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame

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
