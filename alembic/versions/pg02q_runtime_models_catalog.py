"""Create the normalized runtime model catalog and seed supported models."""

import json

import sqlalchemy as sa

from alembic import op

revision = "pg02q_runtime_models_catalog"
down_revision = "pg02p_data_driven_routing_matrix"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "runtime_models",
        sa.Column("runtime", sa.Text(), primary_key=True),
        sa.Column("model", sa.Text(), primary_key=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("quota_bucket", sa.Text(), nullable=False),
        sa.Column("supported_efforts", sa.Text(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.Float(precision=53), nullable=False),
        *(
            sa.CheckConstraint(
                f"length(trim({field})) > 0", name=f"runtime_models_{field}_nonempty"
            )
            for field in (
                "runtime",
                "model",
                "provider",
                "quota_bucket",
                "supported_efforts",
            )
        ),
    )
    groups = (
        (
            "codex",
            "openai",
            "openai",
            ("low", "medium", "high", "xhigh"),
            (
                "gpt-6.3-astra",
                "gpt-6.2-sol",
                "gpt-6.1-terra",
                "gpt-6-luna",
                "gpt-6-astra",
                "gpt-6.1-sol",
                "gpt-6-sol",
            ),
        ),
        (
            "agy",
            "google",
            "gemini",
            ("low", "medium", "high", "xhigh", "max"),
            (
                "gemini-helium",
                "gemini-4-hydrogen",
                "gemini-4-neon",
                "gemini-4-carbon",
            ),
        ),
        (
            "agy",
            "google",
            "claude",
            ("low", "medium", "high", "xhigh", "max"),
            (
                "claude-sonnet-5-5",
                "claude-opus-5-5",
            ),
        ),
        (
            "gemini",
            "google",
            "gemini",
            (),
            (
                "gemini-2.5-pro",
                "gemini-2.5-flash",
                "gemini-2.5-flash-lite",
            ),
        ),
    )
    op.get_bind().execute(
        sa.text(
            "INSERT INTO runtime_models "
            "(runtime, model, provider, quota_bucket, supported_efforts, enabled, updated_at) "
            "VALUES (:runtime, :model, :provider, :quota_bucket, :efforts, true, 0)"
        ),
        [
            {
                "runtime": runtime,
                "model": model,
                "provider": provider,
                "quota_bucket": bucket,
                "efforts": json.dumps(efforts),
            }
            for runtime, provider, bucket, efforts, models in groups
            for model in models
        ],
    )


def downgrade() -> None:
    op.drop_table("runtime_models")
