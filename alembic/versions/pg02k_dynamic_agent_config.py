"""Add PostgreSQL dynamic agent and role routing configuration tables."""

import sqlalchemy as sa

from alembic import op

revision = "pg02k_dynamic_agent_config"
down_revision = "pg02j_queued_promotion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agents",
        sa.Column("agent_id", sa.Text(), primary_key=True),
        sa.Column("runtime", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("default_model", sa.Text(), nullable=False),
        sa.Column("default_effort", sa.Text(), nullable=True),
        sa.Column("allowed_models", sa.Text(), nullable=False),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("updated_at", sa.Float(precision=53), nullable=False),
        sa.CheckConstraint(
            "length(trim(agent_id)) > 0", name="agents_agent_id_nonempty"
        ),
        sa.CheckConstraint("length(trim(runtime)) > 0", name="agents_runtime_nonempty"),
        sa.CheckConstraint(
            "length(trim(provider)) > 0", name="agents_provider_nonempty"
        ),
        sa.CheckConstraint(
            "length(trim(default_model)) > 0", name="agents_default_model_nonempty"
        ),
        sa.CheckConstraint(
            "default_effort IS NULL OR length(trim(default_effort)) > 0",
            name="agents_default_effort_nonempty",
        ),
        sa.CheckConstraint(
            "length(trim(allowed_models)) > 0", name="agents_allowed_models_nonempty"
        ),
    )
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


def downgrade() -> None:
    op.drop_table("role_routing")
    op.drop_table("agents")
