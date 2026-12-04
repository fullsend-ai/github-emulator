"""Keep the job most recently handed to each runner.

The runner broker rebuilds a busy runner's hold after a restart. Which job a
runner holds could not be told from the database alone: a finished job keeps
its runner and cancelled conclusion, and job ids reflect creation order, not
hand-out order. The claim now records the job on the runner. NULL means none
recorded; existing runners keep it.

Revision ID: 0023_runner_held_job_id
Revises: 0022_workflow_job_timeout_minutes
Create Date: 2026-12-04
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0023_runner_held_job_id"
down_revision = "0022_workflow_job_timeout_minutes"
branch_labels = None
depends_on = None

_TABLE = "runners"
_COLUMN = "held_job_id"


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
