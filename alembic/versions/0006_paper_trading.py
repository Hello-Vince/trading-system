"""Add paper trading deployment and order management tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "paper_deployments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "release_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("strategy_releases.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("expected_qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("reconciliation_status", sa.String(32), nullable=False),
        sa.Column("idempotency_key", sa.String(255)),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state = 'paused'", name="ck_paper_deployments_state"),
        sa.CheckConstraint("symbol = 'SPY'", name="ck_paper_deployments_symbol"),
        sa.CheckConstraint(
            "reconciliation_status IN ('clean', 'unresolved_order', 'position_drift')",
            name="ck_paper_deployments_reconciliation_status",
        ),
        sa.UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_paper_deployment_idempotency",
        ),
    )
    op.create_index(
        "ix_paper_deployments_owner_created",
        "paper_deployments",
        ["owner_id", "created_at"],
    )
    op.create_index(
        "ix_paper_deployments_release_id",
        "paper_deployments",
        ["release_id"],
    )

    op.create_table(
        "trading_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paper_deployments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("as_of_session", sa.Date(), nullable=False),
        sa.Column("dataset_content_sha256", sa.String(64), nullable=False),
        sa.Column("signal_long", sa.Boolean(), nullable=False),
        sa.Column("observed_qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("target_qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("delta_qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("sizing_price", sa.Numeric(24, 8), nullable=False),
        sa.Column("order_side", sa.String(8)),
        sa.Column("order_qty", sa.Numeric(24, 8)),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("block_reason", sa.Text()),
        sa.Column("software_version", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "outcome IN ('previewed', 'no_trade', 'submitted', 'blocked')",
            name="ck_trading_decisions_outcome",
        ),
        sa.UniqueConstraint(
            "deployment_id",
            "as_of_session",
            name="uq_trading_decisions_deployment_session",
        ),
    )
    op.create_index(
        "ix_trading_decisions_deployment_id",
        "trading_decisions",
        ["deployment_id"],
    )

    op.create_table(
        "order_intents",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "decision_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("trading_decisions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_order_id", sa.String(48), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("side", sa.String(8), nullable=False),
        sa.Column("qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'submitted', 'unknown')",
            name="ck_order_intents_state",
        ),
        sa.CheckConstraint(
            "side IN ('buy', 'sell')",
            name="ck_order_intents_side",
        ),
        sa.UniqueConstraint("decision_id", name="uq_order_intents_decision_id"),
        sa.UniqueConstraint("client_order_id", name="uq_order_intents_client_order_id"),
    )
    op.create_index(
        "ix_order_intents_decision_id",
        "order_intents",
        ["decision_id"],
    )

    op.create_table(
        "broker_orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "intent_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("order_intents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_order_id", sa.String(48), nullable=False),
        sa.Column("broker_order_id", sa.String(64)),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("filled_qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("filled_avg_price", sa.Numeric(24, 8)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('submitted', 'partially_filled', 'filled', 'rejected', 'cancelled', 'unknown')",
            name="ck_broker_orders_status",
        ),
        sa.UniqueConstraint("client_order_id", name="uq_broker_orders_client_order_id"),
    )
    op.create_index(
        "ix_broker_orders_intent_id",
        "broker_orders",
        ["intent_id"],
    )

    op.create_table(
        "broker_order_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "broker_order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("broker_orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("from_status", sa.String(32)),
        sa.Column("to_status", sa.String(32), nullable=False),
        sa.Column("filled_qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("filled_avg_price", sa.Numeric(24, 8)),
        sa.Column("provider_status", sa.String(32)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_broker_order_events_broker_order_id",
        "broker_order_events",
        ["broker_order_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_broker_order_events_broker_order_id", table_name="broker_order_events"
    )
    op.drop_table("broker_order_events")
    op.drop_index("ix_broker_orders_intent_id", table_name="broker_orders")
    op.drop_table("broker_orders")
    op.drop_index("ix_order_intents_decision_id", table_name="order_intents")
    op.drop_table("order_intents")
    op.drop_index("ix_trading_decisions_deployment_id", table_name="trading_decisions")
    op.drop_table("trading_decisions")
    op.drop_index("ix_paper_deployments_release_id", table_name="paper_deployments")
    op.drop_index("ix_paper_deployments_owner_created", table_name="paper_deployments")
    op.drop_table("paper_deployments")
