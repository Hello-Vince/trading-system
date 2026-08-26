from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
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


class DonchianTrendParameters(StrictModel):
    symbol: str = "SPY"
    entry_window: int = Field(default=20, ge=2, le=500)
    exit_window: int = Field(default=10, ge=2, le=500)

    @model_validator(mode="after")
    def validate_windows(self) -> DonchianTrendParameters:
        self.symbol = self.symbol.strip().upper()
        if not self.symbol:
            raise ValueError("symbol is required")
        if self.exit_window > self.entry_window:
            raise ValueError("exit_window must not exceed entry_window")
        return self


class RsiMeanReversionParameters(StrictModel):
    symbol: str = "SPY"
    period: int = Field(default=14, ge=2, le=100)
    oversold: int = Field(default=30, ge=1, le=49)
    overbought: int = Field(default=70, ge=51, le=99)

    @model_validator(mode="after")
    def validate_thresholds(self) -> RsiMeanReversionParameters:
        self.symbol = self.symbol.strip().upper()
        if not self.symbol:
            raise ValueError("symbol is required")
        if self.oversold >= self.overbought:
            raise ValueError("oversold must be less than overbought")
        return self


StrategyName = Literal["sma_trend_v1", "donchian_trend_v1", "rsi_mean_reversion_v1"]


class BacktestRequest(StrictModel):
    dataset_id: uuid.UUID
    strategy: StrategyName = "sma_trend_v1"
    parameters: dict[str, Any] = Field(default_factory=dict)
    initial_cash: float = Field(default=100_000, gt=0)
    commission_bps: float = Field(default=0, ge=0, le=1000)
    slippage_bps: float = Field(default=5, ge=0, le=1000)

    @model_validator(mode="after")
    def validate_parameters(self) -> BacktestRequest:
        if self.strategy == "sma_trend_v1":
            self.parameters = SmaTrendParameters.model_validate(
                self.parameters
            ).model_dump(mode="json")
        elif self.strategy == "donchian_trend_v1":
            self.parameters = DonchianTrendParameters.model_validate(
                self.parameters
            ).model_dump(mode="json")
        else:
            self.parameters = RsiMeanReversionParameters.model_validate(
                self.parameters
            ).model_dump(mode="json")
        return self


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


EntryWindow = Annotated[int, Field(ge=2, le=500)]
ExitWindow = Annotated[int, Field(ge=2, le=500)]


class DonchianParameterGrid(StrictModel):
    entry_windows: list[EntryWindow] = Field(min_length=1)
    exit_windows: list[ExitWindow] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_grid(self) -> DonchianParameterGrid:
        self.entry_windows = sorted(set(self.entry_windows))
        self.exit_windows = sorted(set(self.exit_windows))
        if len(self.entry_windows) * len(self.exit_windows) > 100:
            raise ValueError("parameter grid cannot exceed 100 candidates")
        invalid = [
            (entry, exit_)
            for entry in self.entry_windows
            for exit_ in self.exit_windows
            if exit_ > entry
        ]
        if invalid:
            raise ValueError("every exit window must not exceed every entry window")
        return self


RsiPeriod = Annotated[int, Field(ge=2, le=100)]
OversoldLevel = Annotated[int, Field(ge=1, le=49)]
OverboughtLevel = Annotated[int, Field(ge=51, le=99)]


class RsiParameterGrid(StrictModel):
    periods: list[RsiPeriod] = Field(min_length=1)
    oversold_levels: list[OversoldLevel] = Field(min_length=1)
    overbought_levels: list[OverboughtLevel] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_grid(self) -> RsiParameterGrid:
        self.periods = sorted(set(self.periods))
        self.oversold_levels = sorted(set(self.oversold_levels))
        self.overbought_levels = sorted(set(self.overbought_levels))
        if (
            len(self.periods) * len(self.oversold_levels) * len(self.overbought_levels)
            > 100
        ):
            raise ValueError("parameter grid cannot exceed 100 candidates")
        invalid = [
            (oversold, overbought)
            for oversold in self.oversold_levels
            for overbought in self.overbought_levels
            if oversold >= overbought
        ]
        if invalid:
            raise ValueError(
                "every oversold level must be less than every overbought level"
            )
        return self


class WalkForwardValidation(StrictModel):
    mode: Literal["walk_forward"]
    start_date: date
    end_date: date
    initial_training_years: int = Field(ge=1)
    test_years: int = Field(ge=1)
    step_years: int = Field(ge=1)
    training_mode: Literal["expanding"] = "expanding"

    @model_validator(mode="after")
    def validate_configuration(self) -> WalkForwardValidation:
        if self.end_date <= self.start_date:
            raise ValueError("end_date must be later than start_date")
        if self.training_mode != "expanding":
            raise ValueError("only expanding training_mode is supported")
        if self.step_years < self.test_years:
            raise ValueError(
                "step_years must be at least test_years to prevent overlapping test windows"
            )
        return self


class ExperimentRequest(StrictModel):
    dataset_id: uuid.UUID
    strategy: StrategyName = "sma_trend_v1"
    symbol: Literal["SPY"] = "SPY"
    parameter_grid: dict[str, Any]
    training_window: DateWindow | None = None
    test_window: DateWindow | None = None
    validation: WalkForwardValidation | None = None
    selection_metric: Literal["sharpe"] = "sharpe"
    initial_cash: float = Field(default=100_000, gt=0)
    commission_bps: float = Field(default=0, ge=0, le=1000)
    slippage_bps: float = Field(default=5, ge=0, le=1000)

    @model_validator(mode="after")
    def validate_mode(self) -> ExperimentRequest:
        if self.strategy == "sma_trend_v1":
            self.parameter_grid = SmaParameterGrid.model_validate(
                self.parameter_grid
            ).model_dump(mode="json")
        elif self.strategy == "donchian_trend_v1":
            self.parameter_grid = DonchianParameterGrid.model_validate(
                self.parameter_grid
            ).model_dump(mode="json")
        else:
            self.parameter_grid = RsiParameterGrid.model_validate(
                self.parameter_grid
            ).model_dump(mode="json")

        has_windows = self.training_window is not None and self.test_window is not None
        has_validation = self.validation is not None
        if has_windows == has_validation:
            raise ValueError(
                "provide exactly one of fixed training/test windows or validation config"
            )
        if has_windows:
            assert self.training_window is not None
            assert self.test_window is not None
            if self.training_window.end_date >= self.test_window.start_date:
                raise ValueError("training and test windows must not overlap")
        if has_validation:
            from trading_system.domain.experiments import iter_walk_forward_folds
            from trading_system.domain.strategies import candidate_count

            assert self.validation is not None
            folds = iter_walk_forward_folds(
                start_date=self.validation.start_date,
                end_date=self.validation.end_date,
                initial_training_years=self.validation.initial_training_years,
                test_years=self.validation.test_years,
                step_years=self.validation.step_years,
            )
            if not folds:
                raise ValueError(
                    "validation horizon is too short for at least one complete fold"
                )
            total_candidates = candidate_count(self.strategy, self.parameter_grid)
            if total_candidates * len(folds) > 500:
                raise ValueError("total candidate training runs cannot exceed 500")
        return self


class ExperimentFoldCandidateResponse(StrictModel):
    ordinal: int
    parameters: dict[str, Any]
    training_rank: int | None
    selected: bool
    training_backtest_id: uuid.UUID
    training_metrics: dict[str, Any] | None


class ExperimentFoldResponse(StrictModel):
    fold_number: int
    training_window: DateWindow
    test_window: DateWindow
    resolved_training_window: dict[str, Any]
    resolved_test_window: dict[str, Any]
    candidates: list[ExperimentFoldCandidateResponse]
    selected_parameters: dict[str, Any] | None
    winner_training_backtest_id: uuid.UUID | None
    winner_test_backtest_id: uuid.UUID | None
    training_metrics: dict[str, Any] | None
    test_metrics: dict[str, Any] | None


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
    validation_mode: Literal["fixed", "walk_forward"]
    validation: dict[str, Any] | None
    training_window: DateWindow | None
    test_window: DateWindow | None
    selection_metric: str
    configuration: dict[str, Any]
    candidate_count: int
    fold_count: int | None
    winner_training_backtest_id: uuid.UUID | None
    winner_test_backtest_id: uuid.UUID | None
    summary: dict[str, Any] | None
    artifacts: list[str]
    created_at: datetime


class ExperimentDetailResponse(ExperimentResponse):
    candidates: list[ExperimentCandidateResponse] = Field(default_factory=list)
    folds: list[ExperimentFoldResponse] = Field(default_factory=list)


class StrategyReleaseRequest(StrictModel):
    experiment_id: uuid.UUID
    fold_number: int = Field(ge=1)
    candidate_ordinal: int = Field(ge=0)


class StrategyReleaseTransitionResponse(StrictModel):
    from_state: str | None
    to_state: str
    action: Literal["create", "approve_for_paper", "retire"]
    created_at: datetime


class StrategyReleaseResponse(StrictModel):
    id: uuid.UUID
    state: Literal["draft", "approved_for_paper", "retired"]
    strategy_name: str
    strategy_version: str
    symbol: str
    parameters: dict[str, Any]
    dataset_id: uuid.UUID
    dataset_content_sha256: str
    experiment_id: uuid.UUID
    fold_number: int
    candidate_ordinal: int
    training_backtest_id: uuid.UUID
    execution: dict[str, Any]
    software_version: str
    paper_deployable: bool
    artifacts: list[str]
    created_at: datetime


class StrategyReleaseDetailResponse(StrategyReleaseResponse):
    transitions: list[StrategyReleaseTransitionResponse] = Field(default_factory=list)


class BrokerAccountResponse(StrictModel):
    status: str
    currency: str
    cash: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    equity: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    buying_power: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    trading_blocked: bool
    account_blocked: bool
    shorting_enabled: bool
    pattern_day_trader: bool | None
    multiplier: str


class MarketClockResponse(StrictModel):
    timestamp: datetime
    is_open: bool
    next_open: datetime
    next_close: datetime


class MarketSessionResponse(StrictModel):
    session_date: date
    open: datetime
    close: datetime


class BrokerAssetResponse(StrictModel):
    symbol: str
    status: str
    tradable: bool
    fractionable: bool
    shortable: bool
    marginable: bool
    asset_class: str
    exchange: str


class BrokerPositionResponse(StrictModel):
    symbol: str
    side: str
    qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    avg_entry_price: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None
    current_price: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None
    market_value: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None
    unrealized_pl: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None


class BrokerOrderResponse(StrictModel):
    id: str
    client_order_id: str | None
    symbol: str
    side: str
    qty: Annotated[Decimal | None, Field(json_schema_extra={"type": "string"})] = None
    filled_qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    status: str
    order_type: str
    submitted_at: datetime | None
    filled_at: datetime | None
    filled_avg_price: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None
    limit_price: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None
    stop_price: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None


class BrokerStatusResponse(StrictModel):
    trading_mode: Literal["disabled", "paper"]
    availability: Literal["disabled", "available", "unavailable"]
    unavailable_code: (
        Literal[
            "authentication_failed",
            "timeout",
            "rate_limited",
            "malformed_response",
            "provider_error",
        ]
        | None
    ) = None
    account: BrokerAccountResponse | None = None
    clock: MarketClockResponse | None = None
    calendar: list[MarketSessionResponse] = Field(default_factory=list)
    asset: BrokerAssetResponse | None = None
    positions: list[BrokerPositionResponse] = Field(default_factory=list)
    orders: list[BrokerOrderResponse] = Field(default_factory=list)


class PaperDeploymentCreateRequest(StrictModel):
    release_id: uuid.UUID


class PaperDeploymentSubmitRequest(StrictModel):
    decision_id: uuid.UUID


class TradingDecisionResponse(StrictModel):
    id: uuid.UUID
    deployment_id: uuid.UUID
    as_of_session: date
    dataset_content_sha256: str
    signal_long: bool
    observed_qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    target_qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    delta_qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    sizing_price: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    order_side: Literal["buy", "sell"] | None = None
    order_qty: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None
    outcome: Literal["previewed", "no_trade", "submitted", "blocked"]
    block_reason: str | None = None
    trigger: Literal["scheduled", "manual"] = "manual"
    no_trade_reason: (
        Literal[
            "paused",
            "holiday",
            "market_closed",
            "stale_data",
            "missing_bars",
            "unresolved_order",
            "position_drift",
            "broker_unavailable",
            "release_not_approved",
            "trading_disabled",
            "spy_not_tradable",
            "account_blocked",
            "no_delta",
            "cancelled",
            "kill_switch_engaged",
            "risk_denied",
        ]
        | None
    ) = None
    software_version: str
    created_at: datetime


class OrderIntentResponse(StrictModel):
    id: uuid.UUID
    decision_id: uuid.UUID
    client_order_id: str
    state: Literal["pending", "submitted", "unknown"]
    side: Literal["buy", "sell"]
    qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    created_at: datetime
    updated_at: datetime


class BrokerOrderRecordResponse(StrictModel):
    id: uuid.UUID
    intent_id: uuid.UUID
    client_order_id: str
    broker_order_id: str | None
    status: Literal[
        "submitted",
        "partially_filled",
        "filled",
        "rejected",
        "cancelled",
        "unknown",
    ]
    filled_qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    filled_avg_price: Annotated[
        Decimal | None, Field(json_schema_extra={"type": "string"})
    ] = None
    created_at: datetime
    updated_at: datetime


class PaperDeploymentResponse(StrictModel):
    id: uuid.UUID
    release_id: uuid.UUID
    risk_policy_id: uuid.UUID | None = None
    state: Literal["paused", "active"]
    symbol: str
    expected_qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    reconciliation_status: Literal["clean", "unresolved_order", "position_drift"]
    last_reconciled_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class PaperDeploymentDetailResponse(PaperDeploymentResponse):
    latest_decision: TradingDecisionResponse | None = None
    latest_order: BrokerOrderRecordResponse | None = None


class PaperDeploymentSubmitResponse(StrictModel):
    decision: TradingDecisionResponse
    intent: OrderIntentResponse | None = None
    broker_order: BrokerOrderRecordResponse | None = None
    deployment: PaperDeploymentResponse


class KillSwitchResponse(StrictModel):
    engaged: bool
    updated_at: datetime | None = None


class RiskPolicyLimitsRequest(StrictModel):
    max_position_notional: Annotated[
        Decimal, Field(json_schema_extra={"type": "string"})
    ]
    max_order_notional: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    max_pct_account_equity: Annotated[
        Decimal, Field(json_schema_extra={"type": "string"})
    ]
    max_daily_turnover: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    max_bar_age_sessions: int = Field(ge=0, le=30)


class RiskPolicyResponse(StrictModel):
    id: uuid.UUID
    deployment_id: uuid.UUID
    version: int
    max_position_notional: Annotated[
        Decimal, Field(json_schema_extra={"type": "string"})
    ]
    max_order_notional: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    max_pct_account_equity: Annotated[
        Decimal, Field(json_schema_extra={"type": "string"})
    ]
    max_daily_turnover: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    max_bar_age_sessions: int
    created_at: datetime


class RiskEvaluationRuleResponse(StrictModel):
    rule_name: str
    passed: bool
    message: str


class RiskEvaluationResponse(StrictModel):
    id: uuid.UUID
    deployment_id: uuid.UUID
    policy_id: uuid.UUID
    decision_id: uuid.UUID | None = None
    purpose: Literal["paper_submit", "emergency_flatten"]
    authorized: bool
    kill_switch_engaged: bool
    rules: list[RiskEvaluationRuleResponse] = Field(default_factory=list)
    created_at: datetime


class EmergencyFlattenPreviewResponse(StrictModel):
    id: uuid.UUID
    deployment_id: uuid.UUID
    symbol: str
    order_side: Literal["sell"]
    order_qty: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    sizing_price: Annotated[Decimal, Field(json_schema_extra={"type": "string"})]
    position_hash: str
    state: Literal["previewed", "confirmed", "expired", "failed"]
    expires_at: datetime
    created_at: datetime


class EmergencyFlattenConfirmRequest(StrictModel):
    preview_id: uuid.UUID
    confirmation: Literal["FLATTEN"]


class EmergencyFlattenConfirmResponse(StrictModel):
    preview: EmergencyFlattenPreviewResponse
    broker_order: BrokerOrderRecordResponse


class OperationalAlertResponse(StrictModel):
    id: uuid.UUID
    kind: Literal[
        "stale_data",
        "broker_outage",
        "failed_reconciliation",
        "position_drift",
        "kill_switch_engaged",
    ]
    severity: Literal["warning", "critical"]
    deployment_id: uuid.UUID | None = None
    as_of_session: date | None = None
    fingerprint: str
    detail: dict[str, Any]
    created_at: datetime
