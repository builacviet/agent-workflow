"""Layer: Application
Responsibility: Verify and prepare an independent trusted source snapshot.
Dependencies: Typed worker contracts and injected narrow operations only.
"""

from collections.abc import Callable
from pathlib import Path

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.workers.trusted_git.application.contracts import (
    GitOperation,
    PrepareRequest,
    PrepareResult,
    SnapshotOperation,
    VerifyOperation,
)


class PrepareUseCase:
    def __init__(
        self,
        *,
        root: Path,
        identity: Callable[[], tuple[str, str]],
        verify: VerifyOperation,
        git: GitOperation,
        git_auth: GitOperation,
        snapshot: SnapshotOperation,
    ) -> None:
        self._root, self._identity, self._verify = root, identity, verify
        self._git, self._git_auth, self._snapshot = git, git_auth, snapshot

    def execute(self, request: PrepareRequest) -> PrepareResult:
        request.validate()
        context = request.context
        self._identity()
        self._verify(
            context.repository, context.branch, context.base_sha, request.input_sha
        )
        repo = self._root / "repo"
        repo.mkdir()
        self._git(repo, "init")
        self._git(
            repo,
            "remote",
            "add",
            "origin",
            f"https://github.com/{context.repository}.git",
        )
        self._git_auth(
            repo, "fetch", "--no-tags", "origin", "refs/heads/" + context.branch
        )
        if (
            self._git(repo, "rev-parse", "FETCH_HEAD").decode().strip()
            != request.input_sha
        ):
            raise RuntimeContractError("remote moved during worker fetch")
        self._git(repo, "checkout", "-b", context.branch, "FETCH_HEAD")
        source = self._root / "source"
        source.mkdir(mode=0o777)
        source.chmod(0o777)
        self._snapshot(repo, request.input_sha, source)
        return PrepareResult()
