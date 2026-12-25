"""Replace the legacy handoff status with READY."""

from alembic import op

revision = "pg02m_ready_status"
down_revision = "pg02l_unified_task_states"
branch_labels = None
depends_on = None

_CURRENT_STATUS_SET = (
    "status IN ('DRAFT','QUEUED','READY','IN_PROGRESS','BLOCKED',"
    "'READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED',"
    "'ESCALATED','MERGED','CANCELLED')"
)
_LEGACY_STATUS_SET = (
    "status IN ('DRAFT','QUEUED','AWAITING_HANDOFF','IN_PROGRESS','BLOCKED',"
    "'READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED',"
    "'ESCALATED','MERGED','CANCELLED')"
)


def upgrade() -> None:
    op.execute("UPDATE tasks SET status = 'READY' WHERE status = 'AWAITING_HANDOFF'")
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _CURRENT_STATUS_SET)


def downgrade() -> None:
    op.execute("UPDATE tasks SET status = 'AWAITING_HANDOFF' WHERE status = 'READY'")
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _LEGACY_STATUS_SET)
