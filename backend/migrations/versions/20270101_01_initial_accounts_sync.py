"""initial accounts and review sync

Revision ID: 20270101_01
Revises:
Create Date: 2027-01-01
"""

from typing import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20270101_01"
down_revision: str | None = None
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_accounts_email", "accounts", ["email"], unique=True)
    op.create_table(
        "review_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("course_id", sa.String(length=255), nullable=False),
        sa.Column("word_id", sa.String(length=255), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("device_id", sa.String(length=255), nullable=False),
        sa.Column("payload", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("account_id", "event_id", name="uq_account_event"),
    )
    op.create_index(
        "ix_review_events_account_id", "review_events", ["account_id"], unique=False
    )
    op.create_index("ix_review_events_event_id", "review_events", ["event_id"], unique=False)
    op.create_index("ix_review_events_word_id", "review_events", ["word_id"], unique=False)
    op.create_index(
        "ix_review_events_occurred_at", "review_events", ["occurred_at"], unique=False
    )
    op.create_index(
        "ix_review_events_received_at", "review_events", ["received_at"], unique=False
    )
    op.create_table(
        "generation_jobs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("course_id", sa.String(length=255), nullable=False),
        sa.Column("target_language", sa.String(length=32), nullable=False),
        sa.Column("explanation_language", sa.String(length=32), nullable=False),
        sa.Column("topic", sa.String(length=255), nullable=False),
        sa.Column("words", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, default=0),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("cost_units", sa.Integer(), nullable=False, default=0),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_generation_jobs_account_id", "generation_jobs", ["account_id"])
    op.create_index("ix_generation_jobs_course_id", "generation_jobs", ["course_id"])
    op.create_index("ix_generation_jobs_status", "generation_jobs", ["status"])
    op.create_index("ix_generation_jobs_created_at", "generation_jobs", ["created_at"])


def downgrade() -> None:
    op.drop_table("generation_jobs")
    op.drop_table("review_events")
    op.drop_index("ix_accounts_email", "accounts")
    op.drop_table("accounts")
