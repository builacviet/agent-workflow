"""Layer: Application
Responsibility: Publish tested changes with fail-closed Git and PR guards.
Dependencies: Typed worker contracts and injected narrow operations only.
"""

from pathlib import Path
from urllib.parse import urlencode

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.workers.trusted_git.application.contracts import (
    ChangesOperation,
    GitOperation,
    PublicationClient,
    PublishRequest,
    PublishResult,
    SnapshotOperation,
    VerifyOperation,
    WritableOperation,
)


def select_pr(app: PublicationClient, branch: str) -> int | None:
    prefix = f"/repos/{REPOSITORY}/pulls"
    existing = app.api(
        "GET",
        prefix + "?" + urlencode({"state": "open", "head": "builacviet:" + branch}),
    )
    if not isinstance(existing, list) or len(existing) > 1:
        raise RuntimeContractError("unexpected existing PR")
    if not existing:
        return None
    pr = existing[0]
    if (
        not isinstance(pr, dict)
        or type(pr.get("number")) is not int
        or pr["number"] <= 0
        or pr.get("draft") is not True
        or not isinstance(pr.get("user"), dict)
        or pr["user"].get("login") != app.bot_login
        or type(pr["user"].get("id")) is not int
        or pr["user"]["id"] != app.bot_id
        or not isinstance(pr.get("head"), dict)
        or pr["head"].get("ref") != branch
        or not isinstance(pr["head"].get("repo"), dict)
        or pr["head"]["repo"].get("full_name") != REPOSITORY
        or not isinstance(pr.get("base"), dict)
        or pr["base"].get("ref") != "main"
        or not isinstance(pr["base"].get("repo"), dict)
        or pr["base"]["repo"].get("full_name") != REPOSITORY
    ):
        raise RuntimeContractError("unexpected existing PR")
    return pr["number"]


class PublishUseCase:
    def __init__(
        self,
        *,
        root: Path,
        client: PublicationClient,
        git: GitOperation,
        git_auth: GitOperation,
        snapshot: SnapshotOperation,
        changes: ChangesOperation,
        writable: WritableOperation,
        verify: VerifyOperation,
    ) -> None:
        self._root, self._client = root, client
        self._git, self._git_auth = git, git_auth
        self._snapshot, self._changes = snapshot, changes
        self._writable, self._verify = writable, verify

    def execute(self, request: PublishRequest) -> PublishResult:
        request.validate()
        context = request.context
        app = self._client
        git, git_auth = self._git, self._git_auth
        snapshot, changes, writable = self._snapshot, self._changes, self._writable
        repo, source = self._root / "repo", self._root / "source"
        # Reconstruct immutable input snapshot from Git; coder cannot reach metadata.
        baseline_dir = self._root / "baseline"
        baseline_dir.mkdir()
        baseline = snapshot(repo, request.input_sha, baseline_dir)
        entries = changes(source, baseline, request.write_paths)
        handoff = request.handoff_path
        if handoff not in context.context_paths or not writable(
            handoff, request.write_paths
        ):
            raise RuntimeAdmissionError("unauthorized handoff path")
        entries = [entry for entry in entries if entry["path"] != handoff]
        entries.append(
            {
                "path": handoff,
                "content": (
                    f"Task: {context.task_id}\nBase: {context.base_sha}\n"
                    f"Branch: {context.branch}\nTests: {request.test_summary}\n"
                    "Head: resolve containing commit; awaiting Tech Lead review, no approval/merge.\n"
                ).encode(),
                "mode": "100644",
            }
        )
        for entry in entries:
            target = repo / entry["path"]
            if entry["content"] is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(entry["content"])
        name, email = app.identity()
        git(repo, "config", "user.name", name)
        git(repo, "config", "user.email", email)
        # Explicit allowlisted paths include ignored additions and handoff files.
        git(
            repo,
            "add",
            "--force",
            "--all",
            "--",
            *[entry["path"] for entry in entries],
        )
        for entry in entries:
            if entry["content"] is None:
                if git(repo, "ls-files", "--", entry["path"]).strip():
                    raise RuntimeContractError("deleted path remains staged")
            elif git(repo, "show", ":" + entry["path"]) != entry["content"]:
                raise RuntimeContractError(
                    "staged content differs from tested source/handoff"
                )
        selected = select_pr(app, context.branch)
        if selected is None and not (
            context.current_head_sha is None
            and context.status == "AWAITING_HANDOFF"
            and type(context.completed_review_rounds) is int
            and context.completed_review_rounds == 0
            and request.input_sha == context.base_sha
        ):
            raise RuntimeContractError("missing corrective PR")
        git(
            repo,
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            context.task_id + ": worker implementation",
        )
        sha = git(repo, "rev-parse", "HEAD").decode().strip()
        verify = self._verify
        verify(REPOSITORY, context.branch, context.base_sha, request.input_sha)
        git_auth(repo, "push", "origin", "HEAD:refs/heads/" + context.branch)
        verify(REPOSITORY, context.branch, context.base_sha, sha)
        if select_pr(app, context.branch) != selected:
            raise RuntimeContractError(
                "PR selection changed; operator reconciliation required"
            )
        prefix = f"/repos/{REPOSITORY}/pulls"
        body = f"Worker handoff SHA: {sha}\n{request.test_summary}\nAwaiting Tech Lead; no merge authorization."
        if selected is not None:
            pr = app.api("PATCH", prefix + "/" + str(selected), {"body": body})
        else:
            pr = app.api(
                "POST",
                prefix,
                {
                    "title": context.task_id,
                    "head": context.branch,
                    "base": "main",
                    "draft": True,
                    "body": body,
                },
            )
        if (
            not isinstance(pr, dict)
            or type(pr.get("number")) is not int
            or pr["number"] <= 0
            or (selected is not None and pr["number"] != selected)
            or pr.get("html_url")
            != f"https://github.com/{REPOSITORY}/pull/{pr['number']}"
            or pr.get("draft") is not True
            or not isinstance(pr.get("user"), dict)
            or pr.get("user", {}).get("login") != app.bot_login
            or type(pr.get("user", {}).get("id")) is not int
            or pr["user"]["id"] != app.bot_id
        ):
            raise RuntimeContractError("PR attribution mismatch")
        return PublishResult(
            context.task_id,
            context.repository,
            context.branch,
            context.base_sha,
            sha,
            request.input_sha,
            pr["html_url"],
        )
