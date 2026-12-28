"""Add nullable error_code column and CHECK constraint to agent_dispatches."""

import sqlalchemy as sa

from alembic import op

revision = "pg02o_dispatch_error_code"
down_revision = "pg02n_ready_null_base_sha"
branch_labels = None
depends_on = None

_TABLE_NAME = "agent_dispatches"
_COLUMN_NAME = "error_code"
_CONSTRAINT_NAME = "agent_dispatch_error_code_valid"
_VALID_ERROR_CODES = (
    "LOCAL_TEST_RETRY_EXHAUSTED",
    "CI_REPAIR_LIMIT_EXCEEDED",
    "WORKER_RECEIPT_INVALID",
    "WORKER_TIMEOUT",
    "HANDOFF_ONLY_OUTPUT",
    "NO_CODE_CHANGES_IN_CORRECTIVE_ROUND",
    "PUBLISH_TRANSIENT_FAILED",
    "PREPARE_GIT_FAILED",
    "DYNAMIC_AGENT_UNKNOWN",
    "PRE_LAUNCH_CONFIG_ERROR",
    "PROTECTED_PATH_DENIED",
    "ORPHAN_DISPATCH_EXPIRED",
    "REVIEW_ROUNDS_EXHAUSTED",
    "UNKNOWN_ERROR",
)
_ERROR_CODE_CHECK = (
    "error_code IS NULL OR error_code IN ("
    + ",".join(f"'{code}'" for code in _VALID_ERROR_CODES)
    + ")"
)


def _has_column(inspector: sa.Inspector, table: str, column: str) -> bool:
    return any(col["name"] == column for col in inspector.get_columns(table))


def _has_check_constraint(inspector: sa.Inspector, table: str, name: str) -> bool:
    return any(
        constraint["name"] == name
        for constraint in inspector.get_check_constraints(table)
    )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not _has_column(inspector, _TABLE_NAME, _COLUMN_NAME):
        op.add_column(_TABLE_NAME, sa.Column(_COLUMN_NAME, sa.Text(), nullable=True))
        inspector = sa.inspect(bind)
    if not _has_check_constraint(inspector, _TABLE_NAME, _CONSTRAINT_NAME):
        op.create_check_constraint(_CONSTRAINT_NAME, _TABLE_NAME, _ERROR_CODE_CHECK)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _has_check_constraint(inspector, _TABLE_NAME, _CONSTRAINT_NAME):
        op.drop_constraint(_CONSTRAINT_NAME, _TABLE_NAME, type_="check")
        inspector = sa.inspect(bind)
    if _has_column(inspector, _TABLE_NAME, _COLUMN_NAME):
        op.drop_column(_TABLE_NAME, _COLUMN_NAME)
