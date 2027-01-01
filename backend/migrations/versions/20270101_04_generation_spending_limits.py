"""reserve generation quota and bound the job queue

Revision ID: 20270101_04
Revises: 20270101_03
Create Date: 2027-01-01
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "20270101_04"
down_revision: str | None = "20270101_03"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "generation_jobs",
        sa.Column("reserved_cost_units", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "generation_jobs",
        sa.Column("provider_prompt_tokens", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "generation_jobs",
        sa.Column(
            "provider_completion_tokens",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "generation_jobs",
        sa.Column("provider_total_tokens", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_table(
        "generation_quotas",
        sa.Column("account_id", sa.String(length=36), primary_key=True),
        sa.Column("spent_cost_units", sa.Integer(), server_default="0", nullable=False),
        sa.Column("reserved_cost_units", sa.Integer(), server_default="0", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"], ondelete="CASCADE"),
    )
    op.create_table(
        "generation_queue_capacity",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("active_jobs", sa.Integer(), server_default="0", nullable=False),
    )

    connection = op.get_bind()
    now = datetime.now(UTC)
    quota_by_account: dict[str, dict[str, int | str | datetime]] = {}
    active_jobs = 0
    jobs = connection.execute(
        sa.text(
            """
            SELECT id, account_id, status, attempt_count, max_attempts, cost_units
            FROM generation_jobs
            """
        )
    ).mappings()
    for job in jobs:
        account_id = job["account_id"]
        quota = quota_by_account.setdefault(
            account_id,
            {
                "account_id": account_id,
                "spent_cost_units": 0,
                "reserved_cost_units": 0,
                "updated_at": now,
            },
        )
        quota["spent_cost_units"] += int(job["cost_units"])
        if job["status"] not in {"queued", "running"}:
            continue
        reservation = max(0, int(job["max_attempts"]) - int(job["attempt_count"]))
        quota["reserved_cost_units"] += reservation
        connection.execute(
            sa.text("UPDATE generation_jobs SET reserved_cost_units=:reservation WHERE id=:job_id"),
            {"reservation": reservation, "job_id": job["id"]},
        )
        active_jobs += 1

    if quota_by_account:
        connection.execute(
            sa.insert(
                sa.table(
                    "generation_quotas",
                    sa.column("account_id", sa.String()),
                    sa.column("spent_cost_units", sa.Integer()),
                    sa.column("reserved_cost_units", sa.Integer()),
                    sa.column("updated_at", sa.DateTime(timezone=True)),
                )
            ),
            list(quota_by_account.values()),
        )
    connection.execute(
        sa.insert(
            sa.table(
                "generation_queue_capacity",
                sa.column("id", sa.Integer()),
                sa.column("active_jobs", sa.Integer()),
            )
        ).values(id=1, active_jobs=active_jobs)
    )


def downgrade() -> None:
    op.drop_table("generation_queue_capacity")
    op.drop_table("generation_quotas")
    with op.batch_alter_table("generation_jobs") as batch_op:
        batch_op.drop_column("provider_total_tokens")
        batch_op.drop_column("provider_completion_tokens")
        batch_op.drop_column("provider_prompt_tokens")
        batch_op.drop_column("reserved_cost_units")
