"""add verification, recovery, and authentication rate-limit storage

Revision ID: 20270101_05
Revises: 20270101_04
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20270101_05"
down_revision: str | None = "20270101_04"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "accounts",
        sa.Column("email_verified", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "accounts",
        sa.Column("auth_version", sa.Integer(), server_default="0", nullable=False),
    )
    op.execute("UPDATE accounts SET auth_version = 1")
    op.create_table(
        "auth_email_tokens",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_auth_email_tokens_account_id", "auth_email_tokens", ["account_id"])
    op.create_index(
        "ix_auth_email_tokens_account_purpose",
        "auth_email_tokens",
        ["account_id", "purpose"],
    )
    op.create_table(
        "auth_rate_limits",
        sa.Column("bucket_hash", sa.String(length=64), primary_key=True),
        sa.Column("window_id", sa.Integer(), nullable=False),
        sa.Column("hits", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("auth_rate_limits")
    op.drop_index("ix_auth_email_tokens_account_purpose", table_name="auth_email_tokens")
    op.drop_index("ix_auth_email_tokens_account_id", table_name="auth_email_tokens")
    op.drop_table("auth_email_tokens")
    with op.batch_alter_table("accounts") as batch_op:
        batch_op.drop_column("auth_version")
        batch_op.drop_column("email_verified")
