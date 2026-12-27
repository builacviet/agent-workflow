"""Allow READY tasks to omit base_sha until dispatch claim auto-resolves it."""

from alembic import op

revision = "pg02n_ready_null_base_sha"
down_revision = "pg02m_ready_status"
branch_labels = None
depends_on = None

_CONSTRAINT_NAME = "task_branch_base_sha_when_authorized"
_CURRENT_CHECK = (
    "status = 'DRAFT' OR (status IN ('QUEUED','READY') AND branch IS NOT NULL) "
    "OR (branch IS NOT NULL AND base_sha IS NOT NULL)"
)
_LEGACY_CHECK = (
    "status = 'DRAFT' OR (status = 'QUEUED' AND branch IS NOT NULL) "
    "OR (branch IS NOT NULL AND base_sha IS NOT NULL)"
)


def upgrade() -> None:
    op.drop_constraint(_CONSTRAINT_NAME, "tasks", type_="check")
    op.create_check_constraint(_CONSTRAINT_NAME, "tasks", _CURRENT_CHECK)


def downgrade() -> None:
    op.drop_constraint(_CONSTRAINT_NAME, "tasks", type_="check")
    op.create_check_constraint(_CONSTRAINT_NAME, "tasks", _LEGACY_CHECK)
