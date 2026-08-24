from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest

from trading_system.domain.data import (
    InvalidMarketData,
    bars_from_bytes,
    bars_to_parquet,
    build_manifest,
    content_sha256,
    normalize_bars,
)


def frame(count: int = 5) -> pl.DataFrame:
    start = date(2025, 1, 1)
    return pl.DataFrame(
        {
            "symbol": ["spy"] * count,
            "session_date": [start + timedelta(days=i) for i in range(count)],
            "open": [100.0 + i for i in range(count)],
            "high": [101.0 + i for i in range(count)],
            "low": [99.0 + i for i in range(count)],
            "close": [100.5 + i for i in range(count)],
            "volume": [1000 + i for i in range(count)],
        }
    )


def test_normalize_and_round_trip() -> None:
    normalized = normalize_bars(frame().reverse())
    assert normalized.get_column("symbol").unique().to_list() == ["SPY"]
    payload = bars_to_parquet(normalized)
    restored = bars_from_bytes(payload, "parquet")
    assert restored.equals(normalized)
    assert len(content_sha256(payload)) == 64


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda value: value.drop("close"), "missing columns"),
        (lambda value: pl.concat([value, value.head(1)]), "duplicate"),
        (lambda value: value.with_columns(pl.lit(-1.0).alias("open")), "positive"),
        (lambda value: value.with_columns(pl.lit(50.0).alias("high")), "relationships"),
    ],
)
def test_invalid_bars(mutation: object, message: str) -> None:
    with pytest.raises(InvalidMarketData, match=message):
        normalize_bars(mutation(frame()))  # type: ignore[operator]


def test_manifest_records_reproducibility() -> None:
    bars = normalize_bars(frame())
    payload = bars_to_parquet(bars)
    manifest = build_manifest(
        bars,
        source="test",
        metadata={"adjustment": "all"},
        digest=content_sha256(payload),
    )
    assert manifest["row_count"] == 5
    assert manifest["symbols"] == ["SPY"]
    assert manifest["metadata"] == {"adjustment": "all"}


def test_reject_unknown_import_type() -> None:
    with pytest.raises(InvalidMarketData, match="CSV and Parquet"):
        bars_from_bytes(b"data", "json")
