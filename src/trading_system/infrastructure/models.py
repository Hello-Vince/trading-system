from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("singleton_key = 1", name="ck_users_single_owner"),
        UniqueConstraint("singleton_key", name="uq_users_single_owner"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    singleton_key: Mapped[int] = mapped_column(Integer, default=1)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "kind", "idempotency_key", name="uq_job_idempotency"
        ),
        Index("ix_jobs_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16), default="queued")
    stage: Mapped[str] = mapped_column(String(64), default="queued")
    workflow_id: Mapped[str] = mapped_column(String(128), unique=True)
    resource_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    request_hash: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class Dataset(Base):
    __tablename__ = "datasets"
    __table_args__ = (Index("ix_datasets_owner_created", "owner_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16), default="pending")
    symbols: Mapped[list[str]] = mapped_column(JSON)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    object_prefix: Mapped[str | None] = mapped_column(Text)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    manifest: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class Backtest(Base):
    __tablename__ = "backtests"
    __table_args__ = (Index("ix_backtests_owner_created", "owner_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="RESTRICT"), index=True
    )
    state: Mapped[str] = mapped_column(String(16), default="pending")
    strategy_name: Mapped[str] = mapped_column(String(64))
    strategy_parameters: Mapped[dict[str, Any]] = mapped_column(JSON)
    configuration: Mapped[dict[str, Any]] = mapped_column(JSON)
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    object_prefix: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )

    dataset: Mapped[Dataset] = relationship(lazy="raise")


class Experiment(Base):
    __tablename__ = "experiments"
    __table_args__ = (
        Index("ix_experiments_owner_created", "owner_id", "created_at"),
        CheckConstraint(
            "(validation_mode = 'fixed' AND training_start IS NOT NULL AND training_end IS NOT NULL AND test_start IS NOT NULL AND test_end IS NOT NULL AND validation_config IS NULL) OR (validation_mode = 'walk_forward' AND validation_config IS NOT NULL)",
            name="ck_experiments_validation_mode",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="RESTRICT"), index=True
    )
    state: Mapped[str] = mapped_column(String(16), default="pending")
    strategy_name: Mapped[str] = mapped_column(String(64))
    parameter_grid: Mapped[dict[str, Any]] = mapped_column(JSON)
    validation_mode: Mapped[str] = mapped_column(String(32), default="fixed")
    validation_config: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    training_start: Mapped[date | None] = mapped_column(Date)
    training_end: Mapped[date | None] = mapped_column(Date)
    test_start: Mapped[date | None] = mapped_column(Date)
    test_end: Mapped[date | None] = mapped_column(Date)
    selection_metric: Mapped[str] = mapped_column(String(32))
    configuration: Mapped[dict[str, Any]] = mapped_column(JSON)
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    object_prefix: Mapped[str | None] = mapped_column(Text)
    winner_training_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )
    winner_test_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class ExperimentCandidate(Base):
    __tablename__ = "experiment_candidates"
    __table_args__ = (
        UniqueConstraint(
            "training_backtest_id", name="uq_experiment_candidate_training_backtest"
        ),
        UniqueConstraint(
            "test_backtest_id", name="uq_experiment_candidate_test_backtest"
        ),
    )

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE"), primary_key=True
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON)
    training_backtest_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )
    training_rank: Mapped[int | None] = mapped_column(Integer)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    test_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )


class ExperimentFold(Base):
    __tablename__ = "experiment_folds"

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE"), primary_key=True
    )
    fold_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    requested_train_start: Mapped[date] = mapped_column(Date)
    requested_train_end: Mapped[date] = mapped_column(Date)
    requested_test_start: Mapped[date] = mapped_column(Date)
    requested_test_end: Mapped[date] = mapped_column(Date)
    resolved_train_start: Mapped[date] = mapped_column(Date)
    resolved_train_end: Mapped[date] = mapped_column(Date)
    resolved_test_start: Mapped[date] = mapped_column(Date)
    resolved_test_end: Mapped[date] = mapped_column(Date)
    train_session_count: Mapped[int] = mapped_column(Integer)
    test_session_count: Mapped[int] = mapped_column(Integer)
    selected_parameters: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    winner_training_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )
    winner_test_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )


class ExperimentFoldCandidate(Base):
    __tablename__ = "experiment_fold_candidates"
    __table_args__ = (
        UniqueConstraint(
            "training_backtest_id",
            name="uq_experiment_fold_candidate_training_backtest",
        ),
    )

    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiments.id", ondelete="CASCADE"), primary_key=True
    )
    fold_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON)
    training_backtest_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )
    training_rank: Mapped[int | None] = mapped_column(Integer)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)


class StrategyRelease(Base):
    __tablename__ = "strategy_releases"
    __table_args__ = (
        CheckConstraint(
            "state IN ('draft', 'approved_for_paper', 'retired')",
            name="ck_strategy_releases_state",
        ),
        CheckConstraint("symbol = 'SPY'", name="ck_strategy_releases_symbol"),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_strategy_release_idempotency",
        ),
        Index("ix_strategy_releases_owner_created", "owner_id", "created_at"),
        Index("ix_strategy_releases_experiment_id", "experiment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    state: Mapped[str] = mapped_column(String(32), default="draft")
    strategy_name: Mapped[str] = mapped_column(String(64))
    strategy_version: Mapped[str] = mapped_column(String(16))
    symbol: Mapped[str] = mapped_column(String(16))
    parameters: Mapped[dict[str, Any]] = mapped_column(JSON)
    dataset_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("datasets.id", ondelete="RESTRICT"), index=True
    )
    dataset_content_sha256: Mapped[str] = mapped_column(String(64))
    experiment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("experiments.id", ondelete="RESTRICT")
    )
    fold_number: Mapped[int] = mapped_column(Integer)
    candidate_ordinal: Mapped[int] = mapped_column(Integer)
    training_backtest_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("backtests.id", ondelete="RESTRICT")
    )
    execution: Mapped[dict[str, Any]] = mapped_column(JSON)
    software_version: Mapped[str] = mapped_column(String(32))
    object_prefix: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class StrategyReleaseEvent(Base):
    __tablename__ = "strategy_release_events"
    __table_args__ = (
        CheckConstraint(
            "action IN ('create', 'approve_for_paper', 'retire')",
            name="ck_strategy_release_events_action",
        ),
        UniqueConstraint(
            "release_id",
            "to_state",
            name="uq_strategy_release_event_to_state",
        ),
        Index("ix_strategy_release_events_release_id", "release_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    release_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("strategy_releases.id", ondelete="CASCADE")
    )
    from_state: Mapped[str | None] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    action: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    request_hash: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class PaperDeployment(Base):
    __tablename__ = "paper_deployments"
    __table_args__ = (
        CheckConstraint(
            "state IN ('paused', 'active')",
            name="ck_paper_deployments_state",
        ),
        CheckConstraint("symbol = 'SPY'", name="ck_paper_deployments_symbol"),
        CheckConstraint(
            "reconciliation_status IN ('clean', 'unresolved_order', 'position_drift')",
            name="ck_paper_deployments_reconciliation_status",
        ),
        UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_paper_deployment_idempotency",
        ),
        Index("ix_paper_deployments_owner_created", "owner_id", "created_at"),
        Index("ix_paper_deployments_release_id", "release_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("strategy_releases.id", ondelete="RESTRICT")
    )
    state: Mapped[str] = mapped_column(String(16), default="paused")
    symbol: Mapped[str] = mapped_column(String(16), default="SPY")
    expected_qty: Mapped[Any] = mapped_column(Numeric(24, 8), default=0)
    reconciliation_status: Mapped[str] = mapped_column(String(32), default="clean")
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class PaperDeploymentEvent(Base):
    __tablename__ = "paper_deployment_events"
    __table_args__ = (
        CheckConstraint(
            "action IN ('activate', 'pause')",
            name="ck_paper_deployment_events_action",
        ),
        UniqueConstraint(
            "deployment_id",
            "to_state",
            "action",
            name="uq_paper_deployment_event_transition",
        ),
        Index("ix_paper_deployment_events_deployment_id", "deployment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paper_deployments.id", ondelete="CASCADE")
    )
    from_state: Mapped[str | None] = mapped_column(String(16))
    to_state: Mapped[str] = mapped_column(String(16))
    action: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    request_hash: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class TradingDecision(Base):
    __tablename__ = "trading_decisions"
    __table_args__ = (
        UniqueConstraint(
            "deployment_id",
            "as_of_session",
            name="uq_trading_decisions_deployment_session",
        ),
        CheckConstraint(
            "outcome IN ('previewed', 'no_trade', 'submitted', 'blocked')",
            name="ck_trading_decisions_outcome",
        ),
        CheckConstraint(
            "trigger IN ('scheduled', 'manual')",
            name="ck_trading_decisions_trigger",
        ),
        CheckConstraint(
            "no_trade_reason IS NULL OR no_trade_reason IN ("
            "'paused', 'holiday', 'market_closed', 'stale_data', 'missing_bars', "
            "'unresolved_order', 'position_drift', 'broker_unavailable', "
            "'release_not_approved', 'trading_disabled', 'spy_not_tradable', "
            "'account_blocked', 'no_delta', 'cancelled'"
            ")",
            name="ck_trading_decisions_no_trade_reason",
        ),
        Index("ix_trading_decisions_deployment_id", "deployment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    deployment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paper_deployments.id", ondelete="CASCADE")
    )
    as_of_session: Mapped[date] = mapped_column(Date)
    dataset_content_sha256: Mapped[str] = mapped_column(String(64))
    signal_long: Mapped[bool] = mapped_column(Boolean)
    observed_qty: Mapped[Any] = mapped_column(Numeric(24, 8))
    target_qty: Mapped[Any] = mapped_column(Numeric(24, 8))
    delta_qty: Mapped[Any] = mapped_column(Numeric(24, 8))
    sizing_price: Mapped[Any] = mapped_column(Numeric(24, 8))
    order_side: Mapped[str | None] = mapped_column(String(8))
    order_qty: Mapped[Any | None] = mapped_column(Numeric(24, 8))
    outcome: Mapped[str] = mapped_column(String(16))
    block_reason: Mapped[str | None] = mapped_column(Text)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")
    no_trade_reason: Mapped[str | None] = mapped_column(String(32))
    object_prefix: Mapped[str | None] = mapped_column(Text)
    software_version: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )


class OrderIntent(Base):
    __tablename__ = "order_intents"
    __table_args__ = (
        UniqueConstraint("decision_id", name="uq_order_intents_decision_id"),
        UniqueConstraint("client_order_id", name="uq_order_intents_client_order_id"),
        CheckConstraint(
            "state IN ('pending', 'submitted', 'unknown')",
            name="ck_order_intents_state",
        ),
        CheckConstraint(
            "side IN ('buy', 'sell')",
            name="ck_order_intents_side",
        ),
        Index("ix_order_intents_decision_id", "decision_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    decision_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trading_decisions.id", ondelete="CASCADE")
    )
    client_order_id: Mapped[str] = mapped_column(String(48), unique=True)
    state: Mapped[str] = mapped_column(String(16), default="pending")
    side: Mapped[str] = mapped_column(String(8))
    qty: Mapped[Any] = mapped_column(Numeric(24, 8))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class BrokerOrderRecord(Base):
    __tablename__ = "broker_orders"
    __table_args__ = (
        UniqueConstraint("client_order_id", name="uq_broker_orders_client_order_id"),
        CheckConstraint(
            "status IN ('submitted', 'partially_filled', 'filled', 'rejected', 'cancelled', 'unknown')",
            name="ck_broker_orders_status",
        ),
        Index("ix_broker_orders_intent_id", "intent_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    intent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("order_intents.id", ondelete="CASCADE")
    )
    client_order_id: Mapped[str] = mapped_column(String(48), unique=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    filled_qty: Mapped[Any] = mapped_column(Numeric(24, 8), default=0)
    filled_avg_price: Mapped[Any | None] = mapped_column(Numeric(24, 8))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )


class BrokerOrderEvent(Base):
    __tablename__ = "broker_order_events"
    __table_args__ = (
        Index("ix_broker_order_events_broker_order_id", "broker_order_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    broker_order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("broker_orders.id", ondelete="CASCADE")
    )
    from_status: Mapped[str | None] = mapped_column(String(32))
    to_status: Mapped[str] = mapped_column(String(32))
    filled_qty: Mapped[Any] = mapped_column(Numeric(24, 8))
    filled_avg_price: Mapped[Any | None] = mapped_column(Numeric(24, 8))
    provider_status: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now
    )
