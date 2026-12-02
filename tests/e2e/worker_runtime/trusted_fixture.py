"""Test-only local Git/publication ports around actual trusted worker use cases."""

import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from agent_workflow.budget import dispatch_budget
from agent_workflow.workers.trusted_git.application.contracts import PublicationReceipt
from agent_workflow.workers.trusted_git.application.prepare import PrepareUseCase
from agent_workflow.workers.trusted_git.application.publish import PublishUseCase
from agent_workflow.workers.trusted_git.infrastructure.repository import (
    GitWorkspace,
    git,
    snapshot,
    writable,
)
from agent_workflow.workers.trusted_git.main import decode_prepare, decode_publish

ROOT = Path("/workspace")
SEED_BUNDLE = Path("/opt/fixture/seed.bundle")


class SyntheticIdentity:
    def identity(self):
        return "fixture[bot]", "fixture@invalid.example"


class LocalWorkspace(GitWorkspace):
    def prepare(self, context, input_sha):
        # Seed is an immutable bundle baked only into this derived fixture image.
        repo = ROOT / "repo"
        repo.mkdir()
        git(repo, "init")
        git(repo, "fetch", str(SEED_BUNDLE), "HEAD")
        if git(repo, "rev-parse", "FETCH_HEAD").decode().strip() != input_sha:
            raise ValueError("fixture seed mismatch")
        git(repo, "checkout", "-b", context.branch, "FETCH_HEAD")
        remote = ROOT / "remote.git"
        remote.mkdir()
        git(remote, "init", "--bare")
        git(repo, "remote", "add", "origin", str(remote))
        git(repo, "push", "origin", "HEAD:refs/heads/" + context.branch)
        source = ROOT / "source"
        source.mkdir(mode=0o777)
        source.chmod(0o777)
        snapshot(repo, input_sha, source)

    def push(self, branch):
        git(ROOT / "repo", "push", "origin", "HEAD:refs/heads/" + branch)


def verify(repository, branch, base, expected):
    del repository, base
    actual = git(ROOT / "remote.git", "rev-parse", "refs/heads/" + branch)
    if actual.decode().strip() != expected:
        raise ValueError("disposable remote moved")


class LocalPublication:
    def select(self, branch):
        del branch
        return None

    def publish(self, selected, branch, task_id, body):
        del selected, branch, task_id, body
        # Inert reference only: never sent to GitHub or resolved by a client.
        return PublicationReceipt(
            1, "https://github.com/builacviet/agent-workflow/pull/1"
        )


def execute(phase: str, data: dict) -> None:
    os.environ.update(
        {
            "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
        }
    )
    workspace = LocalWorkspace(SyntheticIdentity(), ROOT)
    with dispatch_budget(data["deadline"]):
        if phase == "prepare":
            # Before the seed exists, validate its immutable commit rather than a remote API.
            PrepareUseCase(
                identity=SyntheticIdentity().identity,
                verify=lambda repository, branch, base, sha: None,
                prepare_source=workspace.prepare,
            ).execute(decode_prepare(data))
        elif phase == "publish":
            result = PublishUseCase(
                client=LocalPublication(),
                workspace=workspace,
                writable=writable,
                verify=verify,
            ).execute(decode_publish(data))
            (ROOT / "result.json").write_text(json.dumps(asdict(result)))
        else:
            raise SystemExit("invalid fixture stage")


if __name__ == "__main__":
    from deny_network import deny_network

    deny_network()
    if len(sys.argv) != 2:
        raise SystemExit("one fixed fixture phase required")
    execute(sys.argv[1], json.load(sys.stdin))
