"""Enforce the single-owner invariant in PostgreSQL."""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("singleton_key", sa.Integer(), server_default="1", nullable=False),
    )
    op.create_check_constraint("ck_users_single_owner", "users", "singleton_key = 1")
    op.create_unique_constraint("uq_users_single_owner", "users", ["singleton_key"])


def downgrade() -> None:
    op.drop_constraint("uq_users_single_owner", "users", type_="unique")
    op.drop_constraint("ck_users_single_owner", "users", type_="check")
    op.drop_column("users", "singleton_key")
