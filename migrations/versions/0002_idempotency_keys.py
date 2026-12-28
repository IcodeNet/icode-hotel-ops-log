"""Keep each report's Idempotency-Key and fingerprint with its job.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-28

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Alembic reads these four names to put the migrations in order. This one comes after 0001.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Both columns may be empty, so the jobs already in the table need no value. The unique index is what refuses a
    # second job with the same key.
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("idempotency_key", sa.String(64), nullable=True))
        batch.add_column(sa.Column("report_hash", sa.String(64), nullable=True))
        batch.create_index("ix_jobs_idempotency_key", ["idempotency_key"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_index("ix_jobs_idempotency_key")
        batch.drop_column("report_hash")
        batch.drop_column("idempotency_key")
