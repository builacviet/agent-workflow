"""Add PRE_PUBLISH_BLOCKED dispatch status and release its global slot."""

from alembic import op

revision = "pg02i_pre_publish_blocked"
down_revision = "pg02h_pr_terminal_states"
branch_labels = None
depends_on = None

_PREVIOUS_STATUS_SET = "status IN ('ACTIVE','BLOCKED','DONE','ACKNOWLEDGED')"
_CURRENT_STATUS_SET = (
    "status IN ('ACTIVE','BLOCKED','PRE_PUBLISH_BLOCKED','DONE','ACKNOWLEDGED')"
)

_PREVIOUS_SLOT_STATE = "(status IN ('ACTIVE','BLOCKED') AND slot IS NOT NULL AND slot = 1) OR (status IN ('DONE','ACKNOWLEDGED') AND slot IS NULL)"
_CURRENT_SLOT_STATE = "(status IN ('ACTIVE','BLOCKED') AND slot IS NOT NULL AND slot = 1) OR (status IN ('DONE','ACKNOWLEDGED','PRE_PUBLISH_BLOCKED') AND slot IS NULL)"


def upgrade() -> None:
    op.drop_constraint("agent_slot_state", "agent_dispatches", type_="check")
    op.drop_constraint("dispatch_status_set", "agent_dispatches", type_="check")
    op.create_check_constraint(
        "dispatch_status_set", "agent_dispatches", _CURRENT_STATUS_SET
    )
    op.create_check_constraint(
        "agent_slot_state", "agent_dispatches", _CURRENT_SLOT_STATE
    )


def downgrade() -> None:
    # Fail atomically if PRE_PUBLISH_BLOCKED records exist; never rewrite history.
    op.drop_constraint("agent_slot_state", "agent_dispatches", type_="check")
    op.drop_constraint("dispatch_status_set", "agent_dispatches", type_="check")
    op.create_check_constraint(
        "dispatch_status_set", "agent_dispatches", _PREVIOUS_STATUS_SET
    )
    op.create_check_constraint(
        "agent_slot_state", "agent_dispatches", _PREVIOUS_SLOT_STATE
    )
