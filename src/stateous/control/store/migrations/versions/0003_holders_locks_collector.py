"""Holders, locks and collector tasks: new columns on `tasks` and five new tables.

The upgrade is one way. A task that a supervisor holds keeps its holder (the
supervisor's name), and its retries stay the same: `failures` is `attempt - 1` for
a task that is claimed or waiting, and `attempt` for every other task.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-06 09:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the columns and the tables, then fill `holder` and `failures` of old tasks."""
    # Plain `ADD COLUMN`, not a batch: a rebuild of `tasks` on SQLite would drop AUTOINCREMENT.
    op.add_column("tasks", sa.Column("holder", sa.String(length=256), nullable=True))
    op.add_column("tasks", sa.Column("claimed_at", sa.DateTime(), nullable=True))
    op.add_column("tasks", sa.Column("reserved_for", sa.String(length=256), nullable=True))
    op.add_column(
        "tasks", sa.Column("failures", sa.Integer(), nullable=False, server_default=sa.text("0"))
    )
    op.add_column(
        "tasks", sa.Column("kind", sa.String(length=16), nullable=False, server_default="state")
    )
    op.add_column("tasks", sa.Column("event", sa.String(length=64), nullable=True))
    op.add_column("tasks", sa.Column("payload", sa.JSON(), nullable=True))
    op.create_index("tasks_holder", "tasks", ["holder"])
    op.create_index("tasks_reserved", "tasks", ["reserved_for"])
    op.create_table(
        "holders",
        sa.Column("holder", sa.String(length=256), nullable=False),
        sa.Column("last_contact", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("holder"),
    )
    op.create_table(
        "quiet_marks",
        sa.Column("holder", sa.String(length=256), nullable=False),
        sa.Column("token", sa.String(length=256), nullable=False),
        sa.Column("since", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("holder", "token"),
    )
    op.create_table(
        "locks",
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=256), nullable=False),
        sa.Column("token", sa.String(length=256), nullable=False),
        sa.Column("since", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("scope", "name", "key"),
    )
    op.create_table(
        "lock_queue",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=256), nullable=False),
        sa.Column("token", sa.String(length=256), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("lock_queue_key", "lock_queue", ["scope", "name", "key", "id"])
    op.create_index("lock_queue_token", "lock_queue", ["token"])
    op.create_table(
        "released_holders",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("holder", sa.String(length=256), nullable=False),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_released_holders_holder", "released_holders", ["holder"])
    _backfill()


def _backfill() -> None:
    """The holder of an old task is its supervisor's name, whatever the task's status:
    a done task keeps its last holder. Its failures are the claims that did not
    finish it: one fewer than `attempt` while the task is claimed or waiting."""
    tasks = sa.table(
        "tasks",
        sa.column("holder", sa.String()),
        sa.column("claimed_by", sa.String()),
        sa.column("failures", sa.Integer()),
        sa.column("attempt", sa.Integer()),
        sa.column("status", sa.String()),
    )
    op.execute(
        tasks.update().where(tasks.c.claimed_by.is_not(None)).values(holder=tasks.c.claimed_by)
    )
    open_claim = tasks.c.status.in_(["claimed", "waiting"])
    op.execute(tasks.update().where(open_claim).values(failures=tasks.c.attempt - 1))
    op.execute(tasks.update().where(~open_claim).values(failures=tasks.c.attempt))


def downgrade() -> None:
    """There is no way back: the upgrade is one way."""
    raise NotImplementedError("0003 is a one-way upgrade; restore the backup")
