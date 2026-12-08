"""Layer: Interfaces/MCP
Responsibility: Validate Tech Lead task write and snapshot requests and map to Application commands.
Dependencies: Pydantic and Tech Lead application contracts.
"""

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from agent_workflow.application.techlead.dtos import (
    ApprovalCommand,
    ContractBlock,
    CreateTaskCommand,
    SnapshotCommand,
    TaskFields,
    UpdateTaskCommand,
)
from agent_workflow.application.techlead.types import (
    CodexEffort,
    ContractBlockType,
    GitHubRepository,
    QcPolicy,
    TaskMilestone,
    TaskPriority,
    TaskStatus,
)
from agent_workflow.application.techlead.validators import MAX_CONTRACT_BLOCKS


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ContractBlockInput(_StrictModel):
    type: ContractBlockType
    text: StrictStr = Field(min_length=1, max_length=2000)

    def to_block(self) -> ContractBlock:
        return ContractBlock(type=self.type, text=self.text)


class ApprovalInput(_StrictModel):
    approved_revision: StrictStr = Field(min_length=64, max_length=64)
    base: StrictStr = Field(min_length=40, max_length=40)
    branch: StrictStr = Field(min_length=7, max_length=106)
    model: StrictStr = Field(min_length=1, max_length=101)
    effort: CodexEffort
    network: StrictBool
    repository: GitHubRepository = "builacviet/agent-dev-commander"

    def to_command(self) -> ApprovalCommand:
        return ApprovalCommand(
            approved_revision=self.approved_revision,
            base=self.base,
            branch=self.branch,
            model=self.model,
            effort=self.effort,
            network=self.network,
            repository=self.repository,
        )


class CreateTaskRequest(_StrictModel):
    task_id: StrictStr = Field(min_length=1, max_length=64)
    title: StrictStr = Field(min_length=1, max_length=300)
    contract: list[ContractBlockInput] = Field(
        min_length=1, max_length=MAX_CONTRACT_BLOCKS
    )
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    milestone: TaskMilestone | None = None
    qc_policy: QcPolicy | None = None
    depends_on: StrictStr | None = Field(default=None, max_length=300)
    dispatch: ApprovalInput | None = None

    def to_command(self) -> CreateTaskCommand:
        return CreateTaskCommand(
            task_id=self.task_id,
            fields=TaskFields(
                title=self.title,
                status=self.status,
                priority=self.priority,
                milestone=self.milestone,
                qc_policy=self.qc_policy,
                depends_on=self.depends_on,
            ),
            contract=tuple(block.to_block() for block in self.contract),
            dispatch=None if self.dispatch is None else self.dispatch.to_command(),
        )


class UpdateTaskRequest(_StrictModel):
    page_id: StrictStr = Field(min_length=32, max_length=36)
    task_id: StrictStr = Field(min_length=1, max_length=64)
    expected_revision: StrictStr = Field(min_length=64, max_length=64)
    title: StrictStr | None = Field(default=None, min_length=1, max_length=300)
    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    milestone: TaskMilestone | None = None
    qc_policy: QcPolicy | None = None
    depends_on: StrictStr | None = Field(default=None, max_length=300)
    contract: list[ContractBlockInput] | None = Field(
        default=None, min_length=1, max_length=MAX_CONTRACT_BLOCKS
    )
    dispatch: ApprovalInput | None = None

    def to_command(self) -> UpdateTaskCommand:
        return UpdateTaskCommand(
            page_id=self.page_id,
            task_id=self.task_id,
            expected_revision=self.expected_revision,
            fields=TaskFields(
                title=self.title,
                status=self.status,
                priority=self.priority,
                milestone=self.milestone,
                qc_policy=self.qc_policy,
                depends_on=self.depends_on,
            ),
            contract=(
                None
                if self.contract is None
                else tuple(block.to_block() for block in self.contract)
            ),
            dispatch=None if self.dispatch is None else self.dispatch.to_command(),
        )


class ApprovalSnapshotRequest(_StrictModel):
    page_id: StrictStr = Field(min_length=32, max_length=36)
    task_id: StrictStr = Field(min_length=1, max_length=64)
    approval: ApprovalInput

    def to_command(self) -> SnapshotCommand:
        return SnapshotCommand(
            page_id=self.page_id,
            task_id=self.task_id,
            approval=self.approval.to_command(),
        )
