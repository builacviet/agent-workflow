"""Layer: Composition
Responsibility: Construct worker use cases and scope credentials/deadline resources.
Dependencies: Worker application contracts, concrete trusted adapters and budget.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from agent_workflow.budget import dispatch_budget
from agent_workflow.workers.trusted_git.app_auth import AppVerifier, GitHubApp
from agent_workflow.workers.trusted_git.application.prepare import PrepareUseCase
from agent_workflow.workers.trusted_git.application.publish import PublishUseCase
from agent_workflow.workers.trusted_git.repository import (
    changes,
    git,
    git_auth,
    snapshot,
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
        root=root,
        identity=app.identity,
        verify=AppVerifier(app),
        git=git,
        git_auth=partial(git_auth, app),
        snapshot=snapshot,
    )


def create_publish(app: GitHubApp, root: Path) -> PublishUseCase:
    return PublishUseCase(
        root=root,
        client=app,
        verify=AppVerifier(app),
        git=git,
        git_auth=partial(git_auth, app),
        snapshot=snapshot,
        changes=changes,
        writable=writable,
    )
