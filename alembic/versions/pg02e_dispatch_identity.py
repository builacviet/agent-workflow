"""Add a durable, shape-checked dispatch identity without backfilling history."""

import sqlalchemy as sa

from alembic import op

revision = "pg02e_dispatch_identity"
down_revision = "pg02d_webhook_digest"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_dispatches", sa.Column("github_app_id", sa.BigInteger()))
    op.add_column(
        "agent_dispatches", sa.Column("github_installation_id", sa.BigInteger())
    )
    op.add_column("agent_dispatches", sa.Column("github_app_slug", sa.Text()))
    op.add_column("agent_dispatches", sa.Column("github_bot_id", sa.BigInteger()))
    op.create_check_constraint(
        "dispatch_github_identity_shape",
        "agent_dispatches",
        "(github_app_id IS NULL AND github_installation_id IS NULL AND github_app_slug IS NULL AND github_bot_id IS NULL) OR "
        "(github_app_id IS NOT NULL AND github_installation_id IS NOT NULL AND github_app_slug IS NOT NULL AND github_bot_id IS NOT NULL "
        "AND github_app_id > 0 AND github_installation_id > 0 AND github_bot_id > 0 AND length(github_app_slug) <= 100 "
        "AND github_app_slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$')",
    )


def downgrade() -> None:
    raise RuntimeError("dispatch identity downgrade is forbidden")
