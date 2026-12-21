"""Add QUEUED task status and allow NULL base_sha while queued."""

from alembic import op

revision = "pg02j_queued_dependency_promotion"
down_revision = "pg02i_pre_publish_blocked"
branch_labels = None
depends_on = None

_PREVIOUS_STATUS_SET = "status IN ('DRAFT','AWAITING_HANDOFF','READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED','ESCALATED','MERGED','CANCELLED')"
_CURRENT_STATUS_SET = "status IN ('DRAFT','QUEUED','AWAITING_HANDOFF','READY_IN_REVIEW','IN_REVIEW','CHANGES_REQUESTED','APPROVED','ESCALATED','MERGED','CANCELLED')"

_PREVIOUS_BRANCH_BASE_SHA = (
    "status = 'DRAFT' OR (branch IS NOT NULL AND base_sha IS NOT NULL)"
)
_CURRENT_BRANCH_BASE_SHA = "status = 'DRAFT' OR (status = 'QUEUED' AND branch IS NOT NULL) OR (branch IS NOT NULL AND base_sha IS NOT NULL)"


def upgrade() -> None:
    op.drop_constraint("task_branch_base_sha_when_authorized", "tasks", type_="check")
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _CURRENT_STATUS_SET)
    op.create_check_constraint(
        "task_branch_base_sha_when_authorized", "tasks", _CURRENT_BRANCH_BASE_SHA
    )


def downgrade() -> None:
    # Fail atomically if QUEUED records exist; never rewrite task history.
    op.drop_constraint("task_branch_base_sha_when_authorized", "tasks", type_="check")
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint("task_status_set", "tasks", _PREVIOUS_STATUS_SET)
    op.create_check_constraint(
        "task_branch_base_sha_when_authorized", "tasks", _PREVIOUS_BRANCH_BASE_SHA
    )
