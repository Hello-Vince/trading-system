from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import polars as pl

BAR_COLUMNS = ("symbol", "session_date", "open", "high", "low", "close", "volume")


class InvalidMarketData(ValueError):
    """Raised when market data violates the canonical daily-bar schema."""


def normalize_bars(frame: pl.DataFrame) -> pl.DataFrame:
    missing = set(BAR_COLUMNS) - set(frame.columns)
    if missing:
        raise InvalidMarketData(f"missing columns: {', '.join(sorted(missing))}")

    try:
        normalized = (
            frame.select(BAR_COLUMNS)
            .with_columns(
                pl.col("symbol").cast(pl.String).str.to_uppercase().str.strip_chars(),
                pl.col("session_date").cast(pl.Date),
                pl.col("open", "high", "low", "close").cast(pl.Float64),
                pl.col("volume").cast(pl.UInt64),
            )
            .sort(["symbol", "session_date"])
        )
    except (TypeError, ValueError, pl.exceptions.PolarsError) as exc:
        raise InvalidMarketData(f"cannot coerce canonical bar schema: {exc}") from exc

    if normalized.is_empty():
        raise InvalidMarketData("dataset contains no bars")
    if normalized.null_count().sum_horizontal().item() != 0:
        raise InvalidMarketData("canonical columns cannot contain nulls")
    if normalized.select((pl.col("symbol") == "").any()).item():
        raise InvalidMarketData("symbols cannot be empty")
    duplicates = normalized.select(
        pl.struct("symbol", "session_date").is_duplicated().any()
    ).item()
    if duplicates:
        raise InvalidMarketData("duplicate symbol/session_date bars")

    invalid_prices = normalized.select(
        pl.any_horizontal(
            ~pl.col("open", "high", "low", "close").is_finite(),
            pl.col("open", "high", "low", "close") <= 0,
        ).any()
    ).item()
    if invalid_prices:
        raise InvalidMarketData("OHLC prices must be finite and positive")

    invalid_ohlc = normalized.select(
        (
            (pl.col("high") < pl.col("low"))
            | (pl.col("high") < pl.col("open"))
            | (pl.col("high") < pl.col("close"))
            | (pl.col("low") > pl.col("open"))
            | (pl.col("low") > pl.col("close"))
        ).any()
    ).item()
    if invalid_ohlc:
        raise InvalidMarketData("OHLC relationships are inconsistent")
    return normalized


def bars_to_parquet(frame: pl.DataFrame) -> bytes:
    stream = io.BytesIO()
    normalize_bars(frame).write_parquet(
        stream,
        compression="zstd",
        statistics=True,
    )
    return stream.getvalue()


def bars_from_bytes(data: bytes, file_type: str) -> pl.DataFrame:
    stream = io.BytesIO(data)
    suffix = file_type.lower().lstrip(".")
    if suffix == "csv":
        frame = pl.read_csv(stream, try_parse_dates=True)
    elif suffix in {"parquet", "pq"}:
        frame = pl.read_parquet(stream)
    else:
        raise InvalidMarketData("only CSV and Parquet imports are supported")
    return normalize_bars(frame)


def content_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_manifest(
    frame: pl.DataFrame,
    *,
    source: str,
    metadata: Mapping[str, Any],
    digest: str,
    retrieved_at: datetime | None = None,
) -> dict[str, Any]:
    normalized = normalize_bars(frame)
    return {
        "schema_version": 1,
        "source": source,
        "symbols": normalized.get_column("symbol")
        .unique(maintain_order=True)
        .to_list(),
        "start_date": str(normalized.get_column("session_date").min()),
        "end_date": str(normalized.get_column("session_date").max()),
        "row_count": normalized.height,
        "content_sha256": digest,
        "retrieved_at": (retrieved_at or datetime.now(UTC)).isoformat(),
        "metadata": dict(metadata),
    }


def manifest_to_bytes(manifest: Mapping[str, Any]) -> bytes:
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
