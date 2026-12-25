"""Add IN_PROGRESS and BLOCKED values to tasks.status check constraint."""

from alembic import op

revision = "pg02l_unified_task_states"
down_revision = "pg02k_dynamic_agent_config"
branch_labels = None
depends_on = None

_PREVIOUS_STATUS_SET = "status IN ('DRAFT','QUEUED','AWAITING_HANDOFF','READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED','ESCALATED','MERGED','CANCELLED')"
_CURRENT_STATUS_SET = "status IN ('DRAFT','QUEUED','AWAITING_HANDOFF','IN_PROGRESS','BLOCKED','READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED','ESCALATED','MERGED','CANCELLED')"


def upgrade() -> None:
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _CURRENT_STATUS_SET)


def downgrade() -> None:
    # Fail atomically if IN_PROGRESS or BLOCKED records exist; never rewrite task history.
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _PREVIOUS_STATUS_SET)
