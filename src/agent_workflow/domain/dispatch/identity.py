"""Layer: Domain
Responsibility: Validate the durable GitHub App dispatch identity.
Dependencies: Python standard library and Domain errors.
"""

import re
from dataclasses import dataclass

from agent_workflow.domain.exceptions import BusinessRuleError


@dataclass(frozen=True, slots=True)
class DispatchIdentity:
    app_id: int
    installation_id: int
    app_slug: str
    bot_id: int

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not int or not 0 < value <= 2**63 - 1
                for value in (self.app_id, self.installation_id, self.bot_id)
            )
            or not isinstance(self.app_slug, str)
            or len(self.app_slug) > 100
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", self.app_slug)
        ):
            raise BusinessRuleError("invalid dispatch identity")
