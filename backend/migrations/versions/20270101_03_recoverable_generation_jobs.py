"""add worker leases to generation jobs

Revision ID: 20270101_03
Revises: 20270101_02
Create Date: 2027-01-01
"""

from typing import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20270101_03"
down_revision: str | None = "20270101_02"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("generation_jobs", sa.Column("worker_id", sa.String(length=36), nullable=True))
    op.add_column(
        "generation_jobs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_generation_jobs_claim",
        "generation_jobs",
        ["status", "lease_expires_at", "created_at"],
    )
    op.execute(
        """
        UPDATE generation_jobs
        SET status='queued', started_at=NULL, attempt_count=0
        WHERE status='running'
        """
    )


def downgrade() -> None:
    op.drop_index("ix_generation_jobs_claim", table_name="generation_jobs")
    with op.batch_alter_table("generation_jobs") as batch_op:
        batch_op.drop_column("lease_expires_at")
        batch_op.drop_column("worker_id")
