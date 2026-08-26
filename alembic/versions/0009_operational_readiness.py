"""Add operational alerts and reconciliation timestamps."""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "paper_deployments",
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "operational_alerts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        sa.Column(
            "deployment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("paper_deployments.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("as_of_session", sa.Date(), nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "kind IN ("
            "'stale_data', 'broker_outage', 'failed_reconciliation', "
            "'position_drift', 'kill_switch_engaged'"
            ")",
            name="ck_operational_alerts_kind",
        ),
        sa.CheckConstraint(
            "severity IN ('warning', 'critical')",
            name="ck_operational_alerts_severity",
        ),
        sa.UniqueConstraint("fingerprint", name="uq_operational_alerts_fingerprint"),
    )
    op.create_index(
        "ix_operational_alerts_kind_created",
        "operational_alerts",
        ["kind", "created_at"],
    )
    op.create_index(
        "ix_operational_alerts_deployment_id",
        "operational_alerts",
        ["deployment_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_operational_alerts_deployment_id", table_name="operational_alerts"
    )
    op.drop_index("ix_operational_alerts_kind_created", table_name="operational_alerts")
    op.drop_table("operational_alerts")
    op.drop_column("paper_deployments", "last_reconciled_at")
