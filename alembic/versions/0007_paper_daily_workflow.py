"""Add paper deployment activation and daily decision workflow fields."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NO_TRADE_REASONS = (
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
)


def upgrade() -> None:
    op.drop_constraint("ck_paper_deployments_state", "paper_deployments", type_="check")
    op.create_check_constraint(
        "ck_paper_deployments_state",
        "paper_deployments",
        "state IN ('paused', 'active')",
    )

    op.create_table(
        "paper_deployment_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paper_deployments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("from_state", sa.String(16)),
        sa.Column("to_state", sa.String(16), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(255)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('activate', 'pause')",
            name="ck_paper_deployment_events_action",
        ),
        sa.UniqueConstraint(
            "deployment_id",
            "to_state",
            "action",
            name="uq_paper_deployment_event_transition",
        ),
    )
    op.create_index(
        "ix_paper_deployment_events_deployment_id",
        "paper_deployment_events",
        ["deployment_id"],
    )

    op.add_column(
        "trading_decisions",
        sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"),
    )
    op.add_column(
        "trading_decisions",
        sa.Column("no_trade_reason", sa.String(32)),
    )
    op.add_column(
        "trading_decisions",
        sa.Column("object_prefix", sa.Text()),
    )
    op.create_check_constraint(
        "ck_trading_decisions_trigger",
        "trading_decisions",
        "trigger IN ('scheduled', 'manual')",
    )
    reason_list = ", ".join(f"'{reason}'" for reason in NO_TRADE_REASONS)
    op.create_check_constraint(
        "ck_trading_decisions_no_trade_reason",
        "trading_decisions",
        f"no_trade_reason IS NULL OR no_trade_reason IN ({reason_list})",
    )
    op.alter_column("trading_decisions", "trigger", server_default=None)


def downgrade() -> None:
    op.drop_constraint(
        "ck_trading_decisions_no_trade_reason", "trading_decisions", type_="check"
    )
    op.drop_constraint(
        "ck_trading_decisions_trigger", "trading_decisions", type_="check"
    )
    op.drop_column("trading_decisions", "object_prefix")
    op.drop_column("trading_decisions", "no_trade_reason")
    op.drop_column("trading_decisions", "trigger")

    op.drop_index(
        "ix_paper_deployment_events_deployment_id",
        table_name="paper_deployment_events",
    )
    op.drop_table("paper_deployment_events")

    op.drop_constraint("ck_paper_deployments_state", "paper_deployments", type_="check")
    op.create_check_constraint(
        "ck_paper_deployments_state",
        "paper_deployments",
        "state = 'paused'",
    )
