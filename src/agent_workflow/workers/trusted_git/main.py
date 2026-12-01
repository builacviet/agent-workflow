"""Trusted developer-worker prepare/publish phases, never workflow DB access."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.budget import check_deadline, dispatch_budget, operation_timeout
from agent_workflow.domain.workflow_identity import validate_sha
from agent_workflow.workers.trusted_git.app_auth import (
    REPOSITORY,
    AppVerifier,
    GitHubApp,
)
from agent_workflow.workers.trusted_git.repository import (
    changes,
    git,
    snapshot,
    writable,
)

ROOT = Path("/workspace")


def git_auth(app: GitHubApp, repo: Path, *args: str) -> bytes:
    import base64

    env = dict(os.environ)
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": "Authorization: Basic "
            + base64.b64encode(("x-access-token:" + app.token()).encode()).decode(),
        }
    )
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "credential.helper=",
                "-C",
                str(repo),
                *args,
            ],
            env=env,
            capture_output=True,
            check=True,
            timeout=operation_timeout(30),
        ).stdout
        check_deadline()
        return result
    except (OSError, subprocess.SubprocessError):
        raise RuntimeExecutionError("worker Git operation failed") from None


def prepare(data: dict, app: GitHubApp) -> None:
    context = data["context"]
    app.identity()
    AppVerifier(app)(
        REPOSITORY, context["branch"], context["base_sha"], data["input_sha"]
    )
    repo = ROOT / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "remote", "add", "origin", f"https://github.com/{REPOSITORY}.git")
    git_auth(
        app,
        repo,
        "fetch",
        "--no-tags",
        "origin",
        "refs/heads/" + context["branch"],
    )
    if git(repo, "rev-parse", "FETCH_HEAD").decode().strip() != data["input_sha"]:
        raise RuntimeContractError("remote moved during worker fetch")
    git(repo, "checkout", "-b", context["branch"], "FETCH_HEAD")
    source = ROOT / "source"
    source.mkdir(mode=0o777)
    source.chmod(0o777)
    snapshot(repo, data["input_sha"], source)


def select_pr(app: GitHubApp, branch: str) -> int | None:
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


def publish(data: dict, app: GitHubApp) -> None:
    context = data["context"]
    repo, source = ROOT / "repo", ROOT / "source"
    # Reconstruct immutable input snapshot from Git; coder cannot reach metadata.
    baseline_dir = ROOT / "baseline"
    baseline_dir.mkdir()
    baseline = snapshot(repo, data["input_sha"], baseline_dir)
    entries = changes(source, baseline, data["write_paths"])
    handoff = data["handoff_path"]
    if handoff not in context["context_paths"] or not writable(
        handoff, data["write_paths"]
    ):
        raise RuntimeAdmissionError("unauthorized handoff path")
    entries = [entry for entry in entries if entry["path"] != handoff]
    entries.append(
        {
            "path": handoff,
            "content": (
                f"Task: {context['task_id']}\nBase: {context['base_sha']}\n"
                f"Branch: {context['branch']}\nTests: {data['test_summary']}\n"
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
    selected = select_pr(app, context["branch"])
    if selected is None and not (
        context.get("current_head_sha", object()) is None
        and context.get("status") == "AWAITING_HANDOFF"
        and type(context.get("completed_review_rounds")) is int
        and context["completed_review_rounds"] == 0
        and data["input_sha"] == context["base_sha"]
    ):
        raise RuntimeContractError("missing corrective PR")
    git(
        repo,
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        context["task_id"] + ": worker implementation",
    )
    sha = git(repo, "rev-parse", "HEAD").decode().strip()
    verify = AppVerifier(app)
    verify(REPOSITORY, context["branch"], context["base_sha"], data["input_sha"])
    git_auth(app, repo, "push", "origin", "HEAD:refs/heads/" + context["branch"])
    verify(REPOSITORY, context["branch"], context["base_sha"], sha)
    if select_pr(app, context["branch"]) != selected:
        raise RuntimeContractError(
            "PR selection changed; operator reconciliation required"
        )
    prefix = f"/repos/{REPOSITORY}/pulls"
    body = f"Worker handoff SHA: {sha}\n{data['test_summary']}\nAwaiting Tech Lead; no merge authorization."
    if selected is not None:
        pr = app.api("PATCH", prefix + "/" + str(selected), {"body": body})
    else:
        pr = app.api(
            "POST",
            prefix,
            {
                "title": context["task_id"],
                "head": context["branch"],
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
        or pr.get("html_url") != f"https://github.com/{REPOSITORY}/pull/{pr['number']}"
        or pr.get("draft") is not True
        or not isinstance(pr.get("user"), dict)
        or pr.get("user", {}).get("login") != app.bot_login
        or type(pr.get("user", {}).get("id")) is not int
        or pr["user"]["id"] != app.bot_id
    ):
        raise RuntimeContractError("PR attribution mismatch")
    result = {
        key: context[key] for key in ("task_id", "repository", "branch", "base_sha")
    }
    result.update(head_sha=sha, input_sha=data["input_sha"], pr_url=pr["html_url"])
    (ROOT / "result.json").write_text(json.dumps(result))


def main() -> None:
    data = json.load(sys.stdin)
    context = data["context"]
    if context["repository"] != REPOSITORY or context["branch"] in {
        "main",
        "master",
    }:
        raise RuntimeAdmissionError("unauthorized repository or branch")
    validate_sha(data["input_sha"])
    app = GitHubApp(
        data["app_id"],
        data["installation_id"],
        Path("/run/.secret/coder-app.pem"),
        data["app_slug"],
        data["bot_id"],
    )
    try:
        with dispatch_budget(data["deadline"]):
            {"prepare": prepare, "publish": publish}[sys.argv[1]](data, app)
    finally:
        app.revoke()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("worker failed; operator reconciliation required") from None
