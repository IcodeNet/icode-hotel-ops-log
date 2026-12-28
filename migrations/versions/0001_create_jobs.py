"""Create the jobs table.

Revision ID: 0001
Revises:
Create Date: 2026-12-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Alembic reads these four names to put the migrations in order. This is the first, so it revises nothing.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Make the jobs table as main.JobRecord describes it: every column, with its type and whether it may be empty,
    the two CHECK rules by their names, and sqlite_autoincrement, so a job's number is never used again."""
    op.create_table(
        "jobs",
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("room", sa.String(3), nullable=False),
        sa.Column("issue", sa.String(200), nullable=False),
        sa.Column("urgency", sa.String(6), nullable=False),
        sa.Column("guest_in_room", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(11), nullable=False),
        sa.Column("reported_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("urgency IN ('low', 'normal', 'urgent')", name="urgency_is_known"),
        sa.CheckConstraint("status IN ('reported', 'assigned', 'in_progress', 'done')", name="status_is_known"),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    """Undo upgrade: drop the jobs table."""
    op.drop_table("jobs")
