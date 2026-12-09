"""Layer: Interfaces/MCP
Responsibility: Validate MCP task backlog phase assignment payloads and map them to Domain models.
Dependencies: Pydantic and Domain task backlog models.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from agent_workflow.domain.task.backlog import (
    PhaseAssignment as DomainPhaseAssignment,
)

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", max_length=100)]
Text = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S(?:.*\S)?$")]


class PhaseAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    agent: Name
    provider: Name | None = None
    model: Text | None = None
    effort: Text | None = None

    def to_domain(self) -> DomainPhaseAssignment:
        return DomainPhaseAssignment(
            agent=self.agent,
            provider=self.provider,
            model=self.model,
            effort=self.effort,
        )
