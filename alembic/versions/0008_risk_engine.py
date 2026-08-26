"""Add risk engine, kill switch, and emergency flatten tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import context, op

revision: str = "0008"
down_revision: str | None = "0007"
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
    "kill_switch_engaged",
    "risk_denied",
)


def upgrade() -> None:
    op.create_table(
        "risk_policies",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paper_deployments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("max_position_notional", sa.Numeric(24, 8), nullable=False),
        sa.Column("max_order_notional", sa.Numeric(24, 8), nullable=False),
        sa.Column("max_pct_account_equity", sa.Numeric(8, 4), nullable=False),
        sa.Column("max_daily_turnover", sa.Numeric(8, 4), nullable=False),
        sa.Column("max_bar_age_sessions", sa.Integer(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(255)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "deployment_id",
            "version",
            name="uq_risk_policies_deployment_version",
        ),
        sa.UniqueConstraint(
            "deployment_id",
            "idempotency_key",
            name="uq_risk_policies_deployment_idempotency",
        ),
    )
    op.create_index(
        "ix_risk_policies_deployment_id",
        "risk_policies",
        ["deployment_id"],
    )

    op.create_table(
        "kill_switch",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("engaged", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_kill_switch_singleton"),
    )
    op.execute(
        sa.text(
            "INSERT INTO kill_switch (id, engaged, updated_at) VALUES (1, TRUE, NOW())"
        )
    )
    op.alter_column("kill_switch", "engaged", server_default=None)

    op.create_table(
        "kill_switch_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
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
            "action IN ('engage', 'disengage')",
            name="ck_kill_switch_events_action",
        ),
        sa.UniqueConstraint(
            "to_state",
            "action",
            "idempotency_key",
            name="uq_kill_switch_event_idempotency",
        ),
    )

    op.create_table(
        "emergency_flatten_previews",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paper_deployments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("order_side", sa.String(8), nullable=False),
        sa.Column("order_qty", sa.Numeric(24, 8), nullable=False),
        sa.Column("sizing_price", sa.Numeric(24, 8), nullable=False),
        sa.Column("position_hash", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(255)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('previewed', 'confirmed', 'expired', 'failed')",
            name="ck_emergency_flatten_previews_state",
        ),
        sa.CheckConstraint(
            "order_side = 'sell'",
            name="ck_emergency_flatten_previews_side",
        ),
    )
    op.create_index(
        "ix_emergency_flatten_previews_deployment_id",
        "emergency_flatten_previews",
        ["deployment_id"],
    )

    op.create_table(
        "risk_evaluations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paper_deployments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "policy_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("risk_policies.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "decision_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("trading_decisions.id", ondelete="CASCADE"),
        ),
        sa.Column(
            "flatten_preview_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("emergency_flatten_previews.id", ondelete="CASCADE"),
        ),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("authorized", sa.Boolean(), nullable=False),
        sa.Column("kill_switch_engaged", sa.Boolean(), nullable=False),
        sa.Column("input_snapshot", postgresql.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('paper_submit', 'emergency_flatten')",
            name="ck_risk_evaluations_purpose",
        ),
    )
    op.create_index(
        "ix_risk_evaluations_deployment_id",
        "risk_evaluations",
        ["deployment_id"],
    )
    op.create_index(
        "ix_risk_evaluations_decision_id",
        "risk_evaluations",
        ["decision_id"],
    )

    op.create_table(
        "risk_evaluation_rules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "evaluation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("risk_evaluations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rule_name", sa.String(64), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.UniqueConstraint(
            "evaluation_id",
            "rule_name",
            name="uq_risk_evaluation_rules_evaluation_rule",
        ),
    )

    op.create_table(
        "risk_audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paper_deployments.id", ondelete="CASCADE"),
        ),
        sa.Column(
            "evaluation_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("risk_evaluations.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "flatten_preview_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("emergency_flatten_previews.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("detail", postgresql.JSON(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(255)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ("
            "'risk_denied', 'cancel_requested', 'cancel_result', "
            "'flatten_previewed', 'flatten_confirmed', 'flatten_failed'"
            ")",
            name="ck_risk_audit_events_action",
        ),
    )
    op.create_index(
        "ix_risk_audit_events_deployment_id",
        "risk_audit_events",
        ["deployment_id"],
    )

    op.add_column(
        "paper_deployments",
        sa.Column(
            "risk_policy_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("risk_policies.id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )

    op.drop_constraint(
        "uq_paper_deployment_event_transition",
        "paper_deployment_events",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_paper_deployment_event_idempotency",
        "paper_deployment_events",
        ["deployment_id", "idempotency_key"],
    )

    op.alter_column("broker_orders", "intent_id", nullable=True)

    connection = op.get_bind()
    if connection is not None and not context.is_offline_mode():
        result = connection.execute(
            sa.text("SELECT id, owner_id FROM paper_deployments")
        )
        deployments = result.fetchall() if result is not None else []
        for deployment_id, owner_id in deployments:
            policy_id = connection.execute(sa.text("SELECT gen_random_uuid()")).scalar()
            connection.execute(
                sa.text(
                    "INSERT INTO risk_policies "
                    "(id, owner_id, deployment_id, version, max_position_notional, "
                    "max_order_notional, max_pct_account_equity, max_daily_turnover, "
                    "max_bar_age_sessions, request_hash, created_at) "
                    "VALUES (:id, :owner_id, :deployment_id, 1, 1000000, 1000000, "
                    "1.00, 2.00, 1, 'migration-default', NOW())"
                ),
                {
                    "id": policy_id,
                    "owner_id": owner_id,
                    "deployment_id": deployment_id,
                },
            )
            connection.execute(
                sa.text(
                    "UPDATE paper_deployments SET risk_policy_id = :policy_id "
                    "WHERE id = :deployment_id"
                ),
                {"policy_id": policy_id, "deployment_id": deployment_id},
            )

    op.drop_constraint(
        "ck_trading_decisions_no_trade_reason",
        "trading_decisions",
        type_="check",
    )
    reason_list = ", ".join(f"'{reason}'" for reason in NO_TRADE_REASONS)
    op.create_check_constraint(
        "ck_trading_decisions_no_trade_reason",
        "trading_decisions",
        f"no_trade_reason IS NULL OR no_trade_reason IN ({reason_list})",
    )


def downgrade() -> None:
    op.alter_column("broker_orders", "intent_id", nullable=False)

    op.drop_constraint(
        "ck_trading_decisions_no_trade_reason",
        "trading_decisions",
        type_="check",
    )
    old_reasons = NO_TRADE_REASONS[:-2]
    reason_list = ", ".join(f"'{reason}'" for reason in old_reasons)
    op.create_check_constraint(
        "ck_trading_decisions_no_trade_reason",
        "trading_decisions",
        f"no_trade_reason IS NULL OR no_trade_reason IN ({reason_list})",
    )

    op.drop_constraint(
        "uq_paper_deployment_event_idempotency",
        "paper_deployment_events",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_paper_deployment_event_transition",
        "paper_deployment_events",
        ["deployment_id", "to_state", "action"],
    )

    op.drop_column("paper_deployments", "risk_policy_id")

    op.drop_index("ix_risk_audit_events_deployment_id", table_name="risk_audit_events")
    op.drop_table("risk_audit_events")

    op.drop_table("risk_evaluation_rules")

    op.drop_index("ix_risk_evaluations_decision_id", table_name="risk_evaluations")
    op.drop_index("ix_risk_evaluations_deployment_id", table_name="risk_evaluations")
    op.drop_table("risk_evaluations")

    op.drop_index(
        "ix_emergency_flatten_previews_deployment_id",
        table_name="emergency_flatten_previews",
    )
    op.drop_table("emergency_flatten_previews")

    op.drop_table("kill_switch_events")
    op.drop_table("kill_switch")

    op.drop_index("ix_risk_policies_deployment_id", table_name="risk_policies")
    op.drop_table("risk_policies")
