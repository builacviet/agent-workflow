"""Extend task status constraint for GitHub PR terminal states."""

import sqlalchemy as sa

from alembic import op

revision = "pg02h_pr_terminal_states"
down_revision = "pg02g_partial_dispatch_replay"
branch_labels = None
depends_on = None

_PREVIOUS = "status IN ('DRAFT','AWAITING_HANDOFF','READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED','ESCALATED')"
_CURRENT = "status IN ('DRAFT','AWAITING_HANDOFF','READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED','ESCALATED','MERGED','CANCELLED')"


def upgrade() -> None:
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _CURRENT)
    op.add_column(
        "controller_ci_tasks",
        sa.Column("pr_checked_at", sa.Float(precision=53), nullable=True),
    )


def downgrade() -> None:
    # Fail atomically if terminal records exist; never rewrite task history.
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _PREVIOUS)
    op.drop_column("controller_ci_tasks", "pr_checked_at")
