"""Layer: Composition
Responsibility: Construct worker use cases and scope credentials/deadline resources.
Dependencies: Worker application contracts, concrete trusted adapters and budget.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from agent_workflow.contracts.budget import dispatch_budget
from agent_workflow.contracts.workflow_identity import REPOSITORY
from agent_workflow.workers.trusted_git.application.prepare import PrepareUseCase
from agent_workflow.workers.trusted_git.application.publish import PublishUseCase
from agent_workflow.workers.trusted_git.infrastructure.app_auth import (
    AppVerifier,
    GitHubApp,
)
from agent_workflow.workers.trusted_git.infrastructure.github import (
    GitHubBranchEnsurer,
    GitHubPublication,
)
from agent_workflow.workers.trusted_git.infrastructure.repository import (
    GitWorkspace,
    writable,
)


@dataclass(frozen=True)
class WorkerSettings:
    app_id: int
    installation_id: int
    app_slug: str
    bot_id: int
    deadline: float


@contextmanager
def worker_scope(settings: WorkerSettings) -> Iterator[GitHubApp]:
    app = GitHubApp(
        settings.app_id,
        settings.installation_id,
        Path("/run/.secret/coder-app.pem"),
        settings.app_slug,
        settings.bot_id,
    )
    try:
        with dispatch_budget(settings.deadline):
            yield app
    finally:
        app.revoke()


def create_prepare(app: GitHubApp, root: Path) -> PrepareUseCase:
    return PrepareUseCase(
        identity=app.identity,
        verify=AppVerifier(app),
        prepare_source=GitWorkspace(app, root).prepare,
        ensure_branch=GitHubBranchEnsurer({REPOSITORY}, app),
    )


def create_publish(app: GitHubApp, root: Path) -> PublishUseCase:
    return PublishUseCase(
        client=GitHubPublication(app),
        workspace=GitWorkspace(app, root),
        verify=AppVerifier(app),
        writable=writable,
    )
