"""Drop the superseded role routing table."""

import sqlalchemy as sa

from alembic import op

revision = "pg02r_drop_role_routing"
down_revision = "pg02q_runtime_models_catalog"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("role_routing")


def downgrade() -> None:
    op.create_table(
        "role_routing",
        sa.Column("role", sa.Text(), primary_key=True),
        sa.Column("phase", sa.Text(), primary_key=True),
        sa.Column(
            "default_agent",
            sa.Text(),
            sa.ForeignKey("agents.agent_id"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.Float(precision=53), nullable=False),
        sa.CheckConstraint("length(trim(role)) > 0", name="role_routing_role_nonempty"),
        sa.CheckConstraint(
            "length(trim(phase)) > 0", name="role_routing_phase_nonempty"
        ),
        sa.CheckConstraint(
            "length(trim(default_agent)) > 0",
            name="role_routing_default_agent_nonempty",
        ),
    )
