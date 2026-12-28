"""Keep the engineer a job is assigned to.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Alembic reads these four names to put the migrations in order. This one comes after 0002.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Empty until the duty manager assigns the job, so the jobs already in the table need no value.
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("assigned_to", sa.String(60), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("assigned_to")
