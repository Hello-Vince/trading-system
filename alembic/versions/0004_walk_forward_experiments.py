"""Add walk-forward experiment folds and validation configuration."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "experiments",
        sa.Column(
            "validation_mode",
            sa.String(32),
            nullable=False,
            server_default="fixed",
        ),
    )
    op.add_column("experiments", sa.Column("validation_config", sa.JSON()))
    op.alter_column("experiments", "training_start", nullable=True)
    op.alter_column("experiments", "training_end", nullable=True)
    op.alter_column("experiments", "test_start", nullable=True)
    op.alter_column("experiments", "test_end", nullable=True)
    op.create_check_constraint(
        "ck_experiments_validation_mode",
        "experiments",
        "(validation_mode = 'fixed' AND training_start IS NOT NULL AND training_end IS NOT NULL AND test_start IS NOT NULL AND test_end IS NOT NULL AND validation_config IS NULL) OR (validation_mode = 'walk_forward' AND validation_config IS NOT NULL)",
    )
    op.create_table(
        "experiment_folds",
        sa.Column(
            "experiment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("experiments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("fold_number", sa.Integer(), primary_key=True),
        sa.Column("requested_train_start", sa.Date(), nullable=False),
        sa.Column("requested_train_end", sa.Date(), nullable=False),
        sa.Column("requested_test_start", sa.Date(), nullable=False),
        sa.Column("requested_test_end", sa.Date(), nullable=False),
        sa.Column("resolved_train_start", sa.Date(), nullable=False),
        sa.Column("resolved_train_end", sa.Date(), nullable=False),
        sa.Column("resolved_test_start", sa.Date(), nullable=False),
        sa.Column("resolved_test_end", sa.Date(), nullable=False),
        sa.Column("train_session_count", sa.Integer(), nullable=False),
        sa.Column("test_session_count", sa.Integer(), nullable=False),
        sa.Column("selected_parameters", sa.JSON()),
        sa.Column(
            "winner_training_backtest_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("backtests.id", ondelete="RESTRICT"),
        ),
        sa.Column(
            "winner_test_backtest_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("backtests.id", ondelete="RESTRICT"),
        ),
    )
    op.create_table(
        "experiment_fold_candidates",
        sa.Column(
            "experiment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("experiments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("fold_number", sa.Integer(), primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column(
            "training_backtest_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("backtests.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("training_rank", sa.Integer()),
        sa.Column("selected", sa.Boolean(), nullable=False),
        sa.UniqueConstraint(
            "training_backtest_id",
            name="uq_experiment_fold_candidate_training_backtest",
        ),
    )


def downgrade() -> None:
    op.drop_table("experiment_fold_candidates")
    op.drop_table("experiment_folds")
    op.drop_constraint("ck_experiments_validation_mode", "experiments", type_="check")
    op.alter_column("experiments", "test_end", nullable=False)
    op.alter_column("experiments", "test_start", nullable=False)
    op.alter_column("experiments", "training_end", nullable=False)
    op.alter_column("experiments", "training_start", nullable=False)
    op.drop_column("experiments", "validation_config")
    op.drop_column("experiments", "validation_mode")
