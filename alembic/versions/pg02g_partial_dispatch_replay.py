"""Replace unconditional dispatch replay constraints with partial unique indexes."""

import sqlalchemy as sa

from alembic import op

revision = "pg02g_partial_dispatch_replay"
down_revision = "pg02f_task_backlog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("dispatch_replay_guard", "agent_dispatches", type_="unique")
    op.drop_constraint("agent_dispatch_identity", "agent_dispatches", type_="unique")
    op.create_index(
        "dispatch_replay_guard",
        "agent_dispatches",
        ["task_id", "round_number", "input_sha"],
        unique=True,
        postgresql_where=sa.text("status <> 'ACKNOWLEDGED'"),
    )
    op.create_index(
        "agent_dispatch_identity",
        "agent_dispatches",
        ["role", "phase", "subject_type", "subject_id", "subject_version"],
        unique=True,
        postgresql_where=sa.text("status <> 'ACKNOWLEDGED'"),
    )


def downgrade() -> None:
    op.drop_index("agent_dispatch_identity", table_name="agent_dispatches")
    op.drop_index("dispatch_replay_guard", table_name="agent_dispatches")
    op.create_unique_constraint(
        "dispatch_replay_guard",
        "agent_dispatches",
        ["task_id", "round_number", "input_sha"],
    )
    op.create_unique_constraint(
        "agent_dispatch_identity",
        "agent_dispatches",
        ["role", "phase", "subject_type", "subject_id", "subject_version"],
    )
