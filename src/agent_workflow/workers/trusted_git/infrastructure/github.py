"""Layer: Infrastructure
Responsibility: Verify branch SHA/ancestry and translate publication API responses.
Dependencies: Typed worker contracts, canonical errors/identity and injected App client.
"""

from typing import Protocol
from urllib.parse import quote, urlencode

from agent_workflow.contracts.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.contracts.workflow_identity import REPOSITORY, validate_sha
from agent_workflow.workers.trusted_git.application.contracts import (
    GitHubHttpStatusError,
    PublicationReceipt,
    PublicationSelection,
)


class AppClient(Protocol):
    @property
    def bot_login(self) -> str: ...
    @property
    def bot_id(self) -> int: ...
    def api(self, method: str, path: str, payload: dict | None = None) -> object: ...


class GitHubVerifier:
    def __init__(self, allowed_repositories: set[str], client: AppClient):
        self.allowed = set(allowed_repositories)
        self._client = client

    def _get(self, endpoint: str):
        return self._client.api("GET", "/" + endpoint)

    def __call__(self, repository: str, branch: str, base: str, head: str) -> None:
        if repository not in self.allowed:
            raise RuntimeAdmissionError("repository is not authorized")
        validate_sha(base)
        validate_sha(head)
        branch_data = self._get(f"repos/{repository}/branches/{quote(branch, safe='')}")
        if branch_data.get("commit", {}).get("sha") != head:
            raise RuntimeContractError("remote branch head is stale or does not match")
        comparison = self._get(f"repos/{repository}/compare/{base}...{head}")
        if comparison.get("status") not in {"ahead", "identical"}:
            raise RuntimeContractError("base is not an ancestor of remote head")


class GitHubBranchEnsurer:
    """Create a missing task branch from base_sha on round 1 only."""

    def __init__(self, allowed_repositories: set[str], client: AppClient) -> None:
        self.allowed = set(allowed_repositories)
        self._client = client

    def __call__(self, repository: str, branch: str, base_sha: str) -> None:
        if (
            repository not in self.allowed
            or not isinstance(branch, str)
            or not branch.strip()
            or branch in {"main", "master"}
        ):
            raise RuntimeAdmissionError("repository or branch is not authorized")
        validate_sha(base_sha)
        branch_endpoint = f"/repos/{repository}/branches/{quote(branch, safe='')}"
        try:
            self._client.api("GET", branch_endpoint)
            return
        except GitHubHttpStatusError as exc:
            if exc.status_code != 404:
                raise
        try:
            commit = self._client.api("GET", f"/repos/{repository}/commits/{base_sha}")
        except GitHubHttpStatusError as exc:
            if exc.status_code == 404:
                raise RuntimeContractError(
                    "base_sha does not exist on repository"
                ) from None
            raise
        if not isinstance(commit, dict) or commit.get("sha") != base_sha:
            raise RuntimeContractError("base_sha does not exist on repository")
        try:
            self._client.api(
                "POST",
                f"/repos/{repository}/git/refs",
                {"ref": f"refs/heads/{branch}", "sha": base_sha},
            )
        except GitHubHttpStatusError as exc:
            if exc.status_code != 422:
                raise


def select_pr(app: AppClient, branch: str) -> PublicationSelection | None:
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
    return PublicationSelection(pr["number"])


class GitHubPublication:
    def __init__(self, app: AppClient) -> None:
        self._app = app

    def select(self, branch: str) -> PublicationSelection | None:
        return select_pr(self._app, branch)

    def publish(
        self, selection: PublicationSelection | None, branch: str, title: str, body: str
    ) -> PublicationReceipt:
        app = self._app
        selected = selection.number if selection is not None else None
        prefix = f"/repos/{REPOSITORY}/pulls"
        if selected is not None:
            pr = app.api("PATCH", prefix + "/" + str(selected), {"body": body})
        else:
            pr = app.api(
                "POST",
                prefix,
                {
                    "title": title,
                    "head": branch,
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
        return PublicationReceipt(pr["number"], pr["html_url"])
