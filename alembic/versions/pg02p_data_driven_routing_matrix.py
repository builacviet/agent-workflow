"""Add persisted role/profile/tier routing preferences."""

import sqlalchemy as sa

from alembic import op

revision = "pg02p_data_driven_routing_matrix"
down_revision = ("pg02o_dispatch_error_code", "pg02n_ready_null_base_sha")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "routing_matrix",
        sa.Column("role", sa.Text(), primary_key=True),
        sa.Column("phase", sa.Text(), primary_key=True),
        sa.Column("worker_profile", sa.Text(), primary_key=True),
        sa.Column("task_tier", sa.Text(), primary_key=True),
        sa.Column("preferred_model", sa.Text(), primary_key=True),
        sa.Column("preferred_effort", sa.Text()),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("quota_bucket", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Float(precision=53), nullable=False),
        sa.CheckConstraint("priority >= 0", name="routing_matrix_priority_nonnegative"),
        sa.UniqueConstraint(
            "role",
            "phase",
            "worker_profile",
            "task_tier",
            "priority",
            name="routing_matrix_priority_unique",
        ),
    )
    defaults = (
        ("dev", "code", "fast", "gemini-4-hydrogen", "medium", "gemini", 10),
        ("dev", "code", "fast", "gemini-helium", "medium", "gemini", 20),
        ("dev", "code", "standard", "gpt-6-luna", "high", "openai", 10),
        ("dev", "code", "standard", "gemini-4-hydrogen", "medium", "gemini", 20),
        ("dev", "code", "strict", "gemini-4-neon", "medium", "gemini", 10),
        ("dev", "code", "strict", "claude-opus-5-5", "medium", "claude", 20),
        ("dev", "code", "strict", "gpt-6-luna", "high", "openai", 30),
        ("reviewer", "review", "fast", "gpt-6-luna", "medium", "openai", 10),
        ("reviewer", "review", "fast", "gemini-4-neon", "medium", "gemini", 20),
        ("reviewer", "review", "standard", "gemini-4-neon", "medium", "gemini", 10),
        ("reviewer", "review", "standard", "gpt-6-luna", "high", "openai", 20),
        ("reviewer", "review", "strict", "claude-opus-5-5", "medium", "claude", 10),
        ("reviewer", "review", "strict", "gemini-4-neon", "medium", "gemini", 20),
        ("reviewer", "review", "strict", "gpt-6-luna", "high", "openai", 30),
    )
    bind = op.get_bind()
    bind.execute(
        sa.text(
            "INSERT INTO routing_matrix (role, phase, worker_profile, task_tier, preferred_model, preferred_effort, priority, quota_bucket, updated_at) "
            "VALUES (:role, :phase, 'backend-py', :tier, :model, :effort, :priority, :quota, 0)"
        ),
        [
            dict(
                role=role,
                phase=phase,
                tier=tier,
                model=model,
                effort=effort,
                priority=priority,
                quota=quota,
            )
            for role, phase, tier, model, effort, quota, priority in defaults
        ],
    )


def downgrade() -> None:
    op.drop_table("routing_matrix")
