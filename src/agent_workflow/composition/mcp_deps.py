"""Layer: Composition
Responsibility: Resolve MCP invocation settings and assemble scoped dependencies.
Dependencies: AppConfig, Application contracts and validators, feature composition.
"""

from agent_workflow.app_config import AppConfig
from agent_workflow.application.techlead.types import GitHubRepository
from agent_workflow.application.techlead.use_cases.comment_notion_task import (
    CommentNotionTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.create_backlog_task import (
    CreateBacklogTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.dispatch_approved_task import (
    DispatchApprovedTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.generate_approval_snapshot import (
    GenerateApprovalSnapshotUseCase,
)
from agent_workflow.application.techlead.use_cases.get_github_pr import (
    GetGitHubPRUseCase,
)
from agent_workflow.application.techlead.use_cases.get_notion_task import (
    GetNotionTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.submit_github_review import (
    SubmitGitHubReviewUseCase,
)
from agent_workflow.application.techlead.use_cases.update_backlog_task import (
    UpdateBacklogTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.verify_github_identity import (
    VerifyGitHubIdentityUseCase,
)
from agent_workflow.application.techlead.use_cases.verify_notion_identity import (
    VerifyNotionIdentityUseCase,
)
from agent_workflow.application.techlead.validators import validate_github_repository
from agent_workflow.composition.techlead_deps import (
    create_commander_dispatch,
    create_dispatch_ledger,
    create_task_guard,
    create_techlead_backlog,
    create_techlead_github,
    create_techlead_notion,
)

_TASK_GUARD = create_task_guard()
_DISPATCH_LEDGER = create_dispatch_ledger()

try:
    from agent_workflow.composition import postgres_mcp
except ModuleNotFoundError as exc:
    if exc.name != "sqlalchemy":
        raise
    # The MCP-only install still serves commands that do not need PostgreSQL.
    postgres_mcp = None


def _workflow_config() -> AppConfig:
    """Validate settings before resolving the optional PostgreSQL dependency."""
    config = AppConfig.from_env()
    if config.pg_runtime_dsn is None:
        raise ValueError("PG_RUNTIME_DSN is required")
    if postgres_mcp is None:
        raise ModuleNotFoundError("No module named 'sqlalchemy'", name="sqlalchemy")
    return config


def review_queue_provider():
    """Load settings for one authorized queue invocation."""
    config = _workflow_config()
    return postgres_mcp.postgres_mcp_review_queue(config)


def review_reads_provider():
    """Load settings for a single authorized review query."""
    config = _workflow_config()
    return postgres_mcp.postgres_mcp_review_reads(config)


def task_operations_provider():
    """Validate invocation settings before loading the PostgreSQL composition."""
    config = _workflow_config()
    return postgres_mcp.postgres_mcp_task_operations(config)


def review_writes_provider():
    """Load settings for one authorized review command."""
    config = _workflow_config()
    return postgres_mcp.postgres_mcp_review_writes(config)


def techlead_github_provider(
    repository: GitHubRepository,
) -> tuple[VerifyGitHubIdentityUseCase, GetGitHubPRUseCase, SubmitGitHubReviewUseCase]:
    """Load settings and assemble a client only for an authorized invocation."""
    repository = validate_github_repository(repository)
    github = create_techlead_github(AppConfig.techlead_github(), repository)
    return (
        VerifyGitHubIdentityUseCase(github=github),
        GetGitHubPRUseCase(github=github),
        SubmitGitHubReviewUseCase(github=github),
    )


def techlead_notion_provider() -> tuple[
    VerifyNotionIdentityUseCase, GetNotionTaskUseCase, CommentNotionTaskUseCase
]:
    """Load settings and assemble a client only for an authorized invocation."""
    notion = create_techlead_notion(AppConfig.techlead_notion())
    return (
        VerifyNotionIdentityUseCase(notion=notion),
        GetNotionTaskUseCase(notion=notion),
        CommentNotionTaskUseCase(notion=notion),
    )


def techlead_backlog_provider() -> tuple[
    CreateBacklogTaskUseCase,
    UpdateBacklogTaskUseCase,
    GenerateApprovalSnapshotUseCase,
]:
    """Load backlog settings and assemble write/snapshot use cases on demand."""
    config = AppConfig.techlead_notion()
    if config.backlog_database_id is None:
        raise ValueError("Tech Lead Notion backlog connection disabled or invalid")
    backlog = create_techlead_backlog(config)
    dispatch = DispatchApprovedTaskUseCase(
        commander=create_commander_dispatch(),
        ledger=_DISPATCH_LEDGER,
    )
    return (
        CreateBacklogTaskUseCase(backlog=backlog, guard=_TASK_GUARD, dispatch=dispatch),
        UpdateBacklogTaskUseCase(backlog=backlog, guard=_TASK_GUARD, dispatch=dispatch),
        GenerateApprovalSnapshotUseCase(backlog=backlog),
    )
