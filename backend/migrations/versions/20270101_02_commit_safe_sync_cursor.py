"""add an account-scoped, commit-safe sync feed position

Revision ID: 20270101_02
Revises: 20270101_01
Create Date: 2027-01-01
"""

from typing import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20270101_02"
down_revision: str | None = "20270101_01"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "accounts",
        sa.Column("sync_feed_position", sa.Integer(), server_default="0", nullable=False),
    )
    with op.batch_alter_table("review_events") as batch_op:
        batch_op.add_column(sa.Column("feed_position", sa.Integer(), nullable=True))

    connection = op.get_bind()
    connection.execute(
        sa.text("UPDATE review_events SET feed_position = id WHERE feed_position IS NULL")
    )
    connection.execute(
        sa.text(
            """
            UPDATE accounts
            SET sync_feed_position = COALESCE(
                (SELECT MAX(feed_position) FROM review_events
                 WHERE review_events.account_id = accounts.id),
                0
            )
            """
        )
    )

    with op.batch_alter_table("review_events") as batch_op:
        batch_op.alter_column(
            "feed_position",
            existing_type=sa.Integer(),
            nullable=False,
        )
        batch_op.create_unique_constraint(
            "uq_account_feed_position",
            ["account_id", "feed_position"],
        )


def downgrade() -> None:
    with op.batch_alter_table("review_events") as batch_op:
        batch_op.drop_constraint("uq_account_feed_position", type_="unique")
        batch_op.drop_column("feed_position")
    with op.batch_alter_table("accounts") as batch_op:
        batch_op.drop_column("sync_feed_position")
