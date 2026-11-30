"""Layer: Application
Responsibility: Define Tech Lead feature type aliases.
Dependencies: Standard library and Tech Lead application contracts.
"""

from typing import Literal

GitHubRepository = Literal[
    "builacviet/agent-workflow", "builacviet/agent-dev-commander"
]
ReviewEvent = Literal["COMMENT", "APPROVE", "REQUEST_CHANGES"]
