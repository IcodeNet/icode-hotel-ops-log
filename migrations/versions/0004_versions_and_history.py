"""Give every job a version number, and keep every change in job_events.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Alembic reads these four names to put the migrations in order. This one comes after 0003.
revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The column may not be empty, so the jobs already in the table need a value: the server default gives them 1.
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False))
    op.create_table(
        "job_events",
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("job_number", sa.Integer(), sa.ForeignKey("jobs.number"), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.Column("role", sa.String(7), nullable=False),
        sa.Column("from_status", sa.String(11), nullable=True),
        sa.Column("to_status", sa.String(11), nullable=False),
        sa.Column("engineer", sa.String(60), nullable=True),
        sa.CheckConstraint("role IN ('staff', 'manager')", name="role_is_known"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_job_events_job_number", "job_events", ["job_number"])


def downgrade() -> None:
    op.drop_index("ix_job_events_job_number", table_name="job_events")
    op.drop_table("job_events")
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("version")
