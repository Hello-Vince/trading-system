from __future__ import annotations

import json

import polars as pl

from trading_system.application.artifacts import dataframe_parquet, json_bytes


def test_artifact_serialization() -> None:
    frame = pl.DataFrame({"value": [1.0, 2.0]})
    assert pl.read_parquet(dataframe_parquet(frame)).equals(frame)
    assert json.loads(json_bytes({"b": 2, "a": 1})) == {"a": 1, "b": 2}
