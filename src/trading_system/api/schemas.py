from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BootstrapRequest(StrictModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(StrictModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class RefreshRequest(StrictModel):
    refresh_token: str


class TokenResponse(StrictModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class UserResponse(StrictModel):
    id: uuid.UUID
    email: EmailStr


class AlpacaDatasetRequest(StrictModel):
    symbols: list[str] = Field(min_length=1, max_length=50)
    start_date: date
    end_date: date
    feed: Literal["iex", "sip"] = "iex"
    adjustment: Literal["raw", "split", "dividend", "all"] = "all"

    @model_validator(mode="after")
    def validate_request(self) -> AlpacaDatasetRequest:
        self.symbols = sorted(
            {item.strip().upper() for item in self.symbols if item.strip()}
        )
        if not self.symbols:
            raise ValueError("at least one nonempty symbol is required")
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be later than start_date")
        return self


class JobAccepted(StrictModel):
    resource_id: uuid.UUID
    job_id: uuid.UUID
    state: str
    status_url: str


class JobResponse(StrictModel):
    id: uuid.UUID
    resource_id: uuid.UUID
    kind: str
    state: str
    stage: str
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class DatasetResponse(StrictModel):
    id: uuid.UUID
    source: str
    state: str
    symbols: list[str]
    start_date: date | None
    end_date: date | None
    content_hash: str | None
    manifest: dict[str, Any] | None
    created_at: datetime


class SmaTrendParameters(StrictModel):
    symbol: str = "SPY"
    short_window: int = Field(default=50, ge=1, le=500)
    long_window: int = Field(default=200, ge=2, le=1000)

    @model_validator(mode="after")
    def validate_windows(self) -> SmaTrendParameters:
        self.symbol = self.symbol.strip().upper()
        if not self.symbol:
            raise ValueError("symbol is required")
        if self.long_window <= self.short_window:
            raise ValueError("long_window must exceed short_window")
        return self


class BacktestRequest(StrictModel):
    dataset_id: uuid.UUID
    strategy: Literal["sma_trend_v1"] = "sma_trend_v1"
    parameters: SmaTrendParameters = Field(default_factory=SmaTrendParameters)
    initial_cash: float = Field(default=100_000, gt=0)
    commission_bps: float = Field(default=0, ge=0, le=1000)
    slippage_bps: float = Field(default=5, ge=0, le=1000)


class BacktestResponse(StrictModel):
    id: uuid.UUID
    dataset_id: uuid.UUID
    state: str
    strategy_name: str
    strategy_parameters: dict[str, Any]
    configuration: dict[str, Any]
    metrics: dict[str, Any] | None
    artifacts: list[str]
    created_at: datetime


class DateWindow(StrictModel):
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def validate_dates(self) -> DateWindow:
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be later than start_date")
        return self


ShortWindow = Annotated[int, Field(ge=1, le=500)]
LongWindow = Annotated[int, Field(ge=2, le=1000)]


class SmaParameterGrid(StrictModel):
    short_windows: list[ShortWindow] = Field(min_length=1)
    long_windows: list[LongWindow] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_grid(self) -> SmaParameterGrid:
        self.short_windows = sorted(set(self.short_windows))
        self.long_windows = sorted(set(self.long_windows))
        if len(self.short_windows) * len(self.long_windows) > 100:
            raise ValueError("parameter grid cannot exceed 100 candidates")
        invalid = [
            (short, long)
            for short in self.short_windows
            for long in self.long_windows
            if short >= long
        ]
        if invalid:
            raise ValueError("every short window must be less than every long window")
        return self


class ExperimentRequest(StrictModel):
    dataset_id: uuid.UUID
    strategy: Literal["sma_trend_v1"] = "sma_trend_v1"
    symbol: Literal["SPY"] = "SPY"
    parameter_grid: SmaParameterGrid
    training_window: DateWindow
    test_window: DateWindow
    selection_metric: Literal["sharpe"] = "sharpe"
    initial_cash: float = Field(default=100_000, gt=0)
    commission_bps: float = Field(default=0, ge=0, le=1000)
    slippage_bps: float = Field(default=5, ge=0, le=1000)

    @model_validator(mode="after")
    def validate_windows(self) -> ExperimentRequest:
        if self.training_window.end_date >= self.test_window.start_date:
            raise ValueError("training and test windows must not overlap")
        return self


class ExperimentCandidateResponse(StrictModel):
    parameters: dict[str, Any]
    training_rank: int | None
    selected: bool
    training_backtest_id: uuid.UUID
    training_metrics: dict[str, Any] | None
    test_backtest_id: uuid.UUID | None
    test_metrics: dict[str, Any] | None


class ExperimentResponse(StrictModel):
    id: uuid.UUID
    dataset_id: uuid.UUID
    state: str
    strategy: str
    parameter_grid: dict[str, Any]
    training_window: DateWindow
    test_window: DateWindow
    selection_metric: str
    configuration: dict[str, Any]
    candidate_count: int
    winner_training_backtest_id: uuid.UUID | None
    winner_test_backtest_id: uuid.UUID | None
    summary: dict[str, Any] | None
    artifacts: list[str]
    created_at: datetime


class ExperimentDetailResponse(ExperimentResponse):
    candidates: list[ExperimentCandidateResponse]
