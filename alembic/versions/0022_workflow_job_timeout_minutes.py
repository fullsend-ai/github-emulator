"""Keep a job's timeout-minutes.

The upstream runner's job token lives for the job's timeout plus a margin,
but the parsed timeout-minutes was never stored, so every token was issued
for the 360-minute default: longer than a short job may run, and expiring
before a long one ends. NULL means the default; existing jobs keep it.

Revision ID: 0022_workflow_job_timeout_minutes
Revises: 0021_runner_registration_broker
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0022_workflow_job_timeout_minutes"
down_revision = "0021_runner_registration_broker"
branch_labels = None
depends_on = None

_TABLE = "workflow_jobs"
_COLUMN = "timeout_minutes"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if _TABLE not in inspector.get_table_names():
        return
    if _COLUMN in {column["name"] for column in inspector.get_columns(_TABLE)}:
        return
    op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if _TABLE not in inspector.get_table_names():
        return
    if _COLUMN not in {column["name"] for column in inspector.get_columns(_TABLE)}:
        return
    op.drop_column(_TABLE, _COLUMN)
