"""Layer: Application
Responsibility: Define Tech Lead feature type aliases.
Dependencies: Standard library and Tech Lead application contracts.
"""

from typing import Literal

GitHubRepository = Literal[
    "builacviet/agent-workflow", "builacviet/agent-dev-commander"
]
ReviewEvent = Literal["COMMENT", "APPROVE", "REQUEST_CHANGES"]
TaskStatus = Literal["Backlog", "In Progress", "Review", "Blocked", "Done"]
TaskPriority = Literal["P0", "P1", "P2"]
TaskMilestone = Literal["MVP", "Planning", "QC", "Operations", "E2E", "Optimize"]
QcPolicy = Literal["required", "skip"]
ContractBlockType = Literal[
    "heading_2", "heading_3", "paragraph", "bulleted_list_item", "numbered_list_item"
]
CodexEffort = Literal[
    "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"
]
DispatchStatus = Literal[
    "starting", "running", "stopped", "refused", "unavailable", "reconcile_required"
]
