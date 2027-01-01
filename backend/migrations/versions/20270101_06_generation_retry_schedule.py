"""schedule retryable provider failures with bounded backoff

Revision ID: 20270101_06
Revises: 20270101_05
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20270101_06"
down_revision: str | None = "20270101_05"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "generation_jobs",
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_generation_jobs_retry",
        "generation_jobs",
        ["status", "next_attempt_at", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_generation_jobs_retry", table_name="generation_jobs")
    op.drop_column("generation_jobs", "next_attempt_at")
