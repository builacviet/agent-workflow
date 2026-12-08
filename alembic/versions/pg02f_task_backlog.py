"""Add DRAFT task backlog columns, constraints, and task_dependencies table."""

import sqlalchemy as sa

from alembic import op

revision = "pg02f_task_backlog"
down_revision = "pg02e_dispatch_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("task_status_set", "tasks", type_="check")
    op.create_check_constraint(
        "task_status_set",
        "tasks",
        "status IN ('DRAFT','AWAITING_HANDOFF','READY_IN_REVIEW','IN_REVIEW',"
        "'CHANGES_REQUESTED','APPROVED','ESCALATED')",
    )
    op.add_column(
        "tasks",
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
    )
    op.add_column(
        "tasks",
        sa.Column(
            "parent_task_id",
            sa.Text(),
            sa.ForeignKey("tasks.task_id"),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "task_parent_not_self",
        "tasks",
        "parent_task_id <> task_id",
    )
    op.alter_column("tasks", "branch", existing_type=sa.Text(), nullable=True)
    op.alter_column("tasks", "base_sha", existing_type=sa.Text(), nullable=True)
    op.create_check_constraint(
        "task_branch_base_sha_when_authorized",
        "tasks",
        "status = 'DRAFT' OR (branch IS NOT NULL AND base_sha IS NOT NULL)",
    )
    op.create_table(
        "task_dependencies",
        sa.Column(
            "task_id", sa.Text(), sa.ForeignKey("tasks.task_id"), primary_key=True
        ),
        sa.Column(
            "depends_on_task_id",
            sa.Text(),
            sa.ForeignKey("tasks.task_id"),
            primary_key=True,
        ),
        sa.CheckConstraint(
            "task_id <> depends_on_task_id", name="task_dependency_not_self"
        ),
    )


def downgrade() -> None:
    raise RuntimeError("task backlog downgrade is forbidden")
