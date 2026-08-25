"""Add immutable strategy releases and audit events."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "strategy_releases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("strategy_name", sa.String(64), nullable=False),
        sa.Column("strategy_version", sa.String(16), nullable=False),
        sa.Column("symbol", sa.String(16), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column(
            "dataset_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("datasets.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("dataset_content_sha256", sa.String(64), nullable=False),
        sa.Column(
            "experiment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("experiments.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("fold_number", sa.Integer(), nullable=False),
        sa.Column("candidate_ordinal", sa.Integer(), nullable=False),
        sa.Column(
            "training_backtest_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("backtests.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("execution", sa.JSON(), nullable=False),
        sa.Column("software_version", sa.String(32), nullable=False),
        sa.Column("object_prefix", sa.Text()),
        sa.Column("idempotency_key", sa.String(255)),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('draft', 'approved_for_paper', 'retired')",
            name="ck_strategy_releases_state",
        ),
        sa.CheckConstraint("symbol = 'SPY'", name="ck_strategy_releases_symbol"),
        sa.UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_strategy_release_idempotency",
        ),
    )
    op.create_index(
        "ix_strategy_releases_owner_created",
        "strategy_releases",
        ["owner_id", "created_at"],
    )
    op.create_index(
        "ix_strategy_releases_experiment_id",
        "strategy_releases",
        ["experiment_id"],
    )
    op.create_table(
        "strategy_release_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "release_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("strategy_releases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("from_state", sa.String(32)),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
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
            "action IN ('create', 'approve_for_paper', 'retire')",
            name="ck_strategy_release_events_action",
        ),
        sa.UniqueConstraint(
            "release_id",
            "to_state",
            name="uq_strategy_release_event_to_state",
        ),
    )
    op.create_index(
        "ix_strategy_release_events_release_id",
        "strategy_release_events",
        ["release_id"],
    )


def downgrade() -> None:
    op.drop_table("strategy_release_events")
    op.drop_table("strategy_releases")
