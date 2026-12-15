"""R1-04A: offline characterization of ambiguous GitHub publish outcomes.

These tests inject an error *after* a simulated remote write was accepted.
They prove local fail-closed behavior, not remote receipt verification, durable
publication intent, real GitHub races, or atomicity across local storage and GitHub.
"""

from __future__ import annotations

import pytest
from test_trusted_git_boundary import prepare, publish

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.workers.trusted_git.infrastructure import (
    repository as worker_repository,
)

BOT = "fixture-app[bot]"

BASE = "a" * 40
PUBLISHED = "b" * 40
BRANCH = "codex/r1-04-uncertain"
HANDOFF = "docs/handoff.md"
PR_URL = f"https://github.com/{REPOSITORY}/pull/7"


@pytest.mark.parametrize("ambiguous_step", ["push", "post", "patch"])
def test_publish_uncertainty_never_emits_success_receipt(
    tmp_path,
    monkeypatch,
    ambiguous_step,
):
    """Lost push/POST/PATCH response cannot become a trusted result.json."""
    import agent_workflow.workers.trusted_git.composition as worker

    root = tmp_path
    (root / "repo").mkdir()
    (root / "source").mkdir()
    monkeypatch.setattr(worker, "ROOT", root, raising=False)
    monkeypatch.setattr(worker_repository, "snapshot", lambda *args: {})
    monkeypatch.setattr(
        worker_repository,
        "changes",
        lambda *args: [
            {"path": "src/fixture.py", "content": b"checked fixture", "mode": "100644"},
        ],
    )
    git_calls = []
    api_calls = []

    def fake_git(repo, *args):
        git_calls.append(args)
        if args[0] == "show":
            return (root / "repo" / args[1][1:]).read_bytes()
        if args[0] == "rev-parse":
            return PUBLISHED.encode()
        return b""

    def fake_git_auth(_app, _repo, *args):
        git_calls.append(args)
        if args[0] == "push" and ambiguous_step == "push":
            # Simulate a push accepted remotely but acknowledgement lost.
            raise RuntimeExecutionError("uncertain Git push response")
        return b""

    monkeypatch.setattr(worker_repository, "git", fake_git)
    monkeypatch.setattr(worker_repository, "git_auth", fake_git_auth)
    monkeypatch.setattr(worker, "AppVerifier", lambda _app: lambda *args: None)

    class FakeApp:
        bot_login = BOT
        bot_id = 123

        def identity(self):
            return BOT, "123+" + BOT + "@users.noreply.github.com"

        def api(self, method, endpoint, payload=None):
            api_calls.append((method, endpoint))
            if method == "GET":
                if ambiguous_step == "patch":
                    return [
                        {
                            "draft": True,
                            "number": 7,
                            "head": {"ref": BRANCH, "repo": {"full_name": REPOSITORY}},
                            "base": {"ref": "main", "repo": {"full_name": REPOSITORY}},
                            "user": {"login": BOT, "id": 123},
                        }
                    ]
                return []
            # Remote request was hypothetically accepted, response was lost.
            raise RuntimeExecutionError("uncertain PR write response")

    with pytest.raises(RuntimeExecutionError, match="uncertain"):
        publish(
            worker,
            {
                "context": {
                    "task_id": "R104",
                    "repository": REPOSITORY,
                    "branch": BRANCH,
                    "base_sha": BASE,
                    "context_paths": [HANDOFF],
                    "current_head_sha": None,
                    "status": "AWAITING_HANDOFF",
                    "completed_review_rounds": 0,
                },
                "input_sha": BASE,
                "write_paths": ["src", "docs"],
                "handoff_path": HANDOFF,
                "test_summary": "synthetic test evidence",
            },
            FakeApp(),
        )

    assert not (root / "result.json").exists()
    assert sum(call[0] == "push" for call in git_calls) == 1
    writes = [method for method, _ in api_calls if method in {"POST", "PATCH"}]
    assert writes == ([] if ambiguous_step == "push" else [ambiguous_step.upper()])
    # A test run does not retry side effects. Recovery needs independent proof.


def _publish_harness(
    tmp_path,
    monkeypatch,
    *,
    entries=None,
    existing_pr=None,
    write_response=None,
):
    import agent_workflow.workers.trusted_git.composition as worker

    root = tmp_path
    (root / "repo").mkdir()
    (root / "source").mkdir()
    monkeypatch.setattr(worker, "ROOT", root, raising=False)
    monkeypatch.setattr(worker_repository, "snapshot", lambda *_args: {})
    monkeypatch.setattr(
        worker_repository,
        "changes",
        lambda *_args: (
            entries
            if entries is not None
            else [{"path": "src/fixture.py", "content": b"checked", "mode": "100644"}]
        ),
    )
    git_calls = []
    api_calls = []

    def fake_git(repo, *args):
        git_calls.append(args)
        if args[0] == "show":
            return (repo / args[1][1:]).read_bytes()
        if args[0] == "rev-parse":
            return PUBLISHED.encode()
        return b""

    monkeypatch.setattr(worker_repository, "git", fake_git)
    monkeypatch.setattr(
        worker_repository,
        "git_auth",
        lambda _app, _repo, *args: git_calls.append(args) or b"",
    )
    monkeypatch.setattr(worker, "AppVerifier", lambda _app: lambda *_args: None)

    class FakeApp:
        bot_login = BOT
        bot_id = 123

        def identity(self):
            return BOT, "123+" + BOT + "@users.noreply.github.com"

        def api(self, method, endpoint, payload=None):
            api_calls.append((method, endpoint, payload))
            if method == "GET" and isinstance(existing_pr, list):
                return [
                    pr
                    | {
                        "head": {"ref": BRANCH, "repo": {"full_name": REPOSITORY}},
                        "base": {"ref": "main", "repo": {"full_name": REPOSITORY}},
                    }
                    for pr in existing_pr
                ]
            return existing_pr if method == "GET" else write_response

    data = {
        "context": {
            "task_id": "C5B-SYNTHETIC",
            "repository": REPOSITORY,
            "branch": BRANCH,
            "base_sha": BASE,
            "context_paths": [HANDOFF],
            "current_head_sha": None,
            "status": "AWAITING_HANDOFF",
            "completed_review_rounds": 0,
        },
        "input_sha": BASE,
        "write_paths": ["src", "docs"],
        "handoff_path": HANDOFF,
        "test_summary": "synthetic test evidence",
    }
    return worker, FakeApp(), data, git_calls, api_calls


def test_git_auth_failure_is_sanitized_runtime_execution_error(monkeypatch, tmp_path):
    import agent_workflow.workers.trusted_git.infrastructure.repository as worker

    class App:
        def token(self):
            return "synthetic-token"

    def fail(*_args, **_kwargs):
        raise OSError("private synthetic Git output")

    monkeypatch.setattr(worker.subprocess, "run", fail)
    with pytest.raises(
        RuntimeExecutionError, match="worker Git operation failed"
    ) as error:
        worker.git_auth(App(), tmp_path, "push", "origin", "HEAD")
    assert error.value.__suppress_context__
    assert "private" not in str(error.value)


def test_prepare_rejects_remote_move_as_contract_error(monkeypatch, tmp_path):
    import agent_workflow.workers.trusted_git.composition as worker

    monkeypatch.setattr(worker, "ROOT", tmp_path, raising=False)
    calls = []

    def fake_git(_repo, *args):
        calls.append(args)
        return b"c" * 40 if args == ("rev-parse", "FETCH_HEAD") else b""

    monkeypatch.setattr(worker_repository, "git", fake_git)
    monkeypatch.setattr(worker_repository, "git_auth", lambda *_args: b"")
    monkeypatch.setattr(worker, "AppVerifier", lambda _app: lambda *_args: None)
    from unittest.mock import Mock

    with pytest.raises(RuntimeContractError, match="remote moved"):
        prepare(
            worker,
            {
                "context": {
                    "repository": REPOSITORY,
                    "branch": BRANCH,
                    "base_sha": BASE,
                },
                "input_sha": BASE,
            },
            Mock(),
        )
    assert ("checkout", "-b", BRANCH, "FETCH_HEAD") not in calls
    assert not (tmp_path / "source").exists()


@pytest.mark.parametrize(
    "context",
    [
        {"repository": "other/repository", "branch": BRANCH},
        {"repository": REPOSITORY, "branch": "main"},
    ],
)
def test_main_rejects_unapproved_repository_or_branch_before_auth(monkeypatch, context):
    import json
    import sys
    from io import StringIO

    import agent_workflow.workers.trusted_git.main as worker

    monkeypatch.setattr(
        worker.sys,
        "stdin",
        StringIO(json.dumps({"context": context, "input_sha": BASE})),
    )
    monkeypatch.setattr(sys, "argv", ["trusted_git", "prepare"])
    monkeypatch.setattr(
        worker,
        "worker_scope",
        lambda *_args: pytest.fail("unauthorized request reached credential setup"),
    )
    with pytest.raises(
        RuntimeAdmissionError, match="unauthorized repository or branch"
    ):
        worker.main()


def test_publish_rejects_unauthorized_handoff_before_git_or_api_effects(
    monkeypatch, tmp_path
):
    worker, app, data, git_calls, api_calls = _publish_harness(tmp_path, monkeypatch)
    data["write_paths"] = ["src"]
    with pytest.raises(RuntimeAdmissionError, match="unauthorized handoff path"):
        publish(worker, data, app)
    assert git_calls == []
    assert api_calls == []
    assert not (tmp_path / "result.json").exists()


def test_publish_allows_writable_handoff_without_context_paths(monkeypatch, tmp_path):
    pr = _selected_pr()
    worker, app, data, _git_calls, _api_calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[pr], write_response=pr
    )
    data["context"]["context_paths"] = []
    publish(worker, data, app)
    assert (tmp_path / "result.json").exists()


@pytest.mark.parametrize(
    ("entry", "mismatch"),
    [
        ({"path": "src/deleted.py", "content": None, "mode": "100644"}, "deleted"),
        (
            {"path": "src/fixture.py", "content": b"checked", "mode": "100644"},
            "content",
        ),
    ],
)
def test_publish_rejects_staged_content_mismatch_before_commit_or_push(
    monkeypatch, tmp_path, entry, mismatch
):
    worker, app, data, git_calls, api_calls = _publish_harness(
        tmp_path, monkeypatch, entries=[entry]
    )
    if mismatch == "deleted":
        target = tmp_path / "repo" / entry["path"]
        target.parent.mkdir(parents=True)
        target.write_bytes(b"original")
    original_git = worker_repository.git

    def mismatched_git(repo, *args):
        if mismatch == "deleted" and args[0] == "ls-files":
            git_calls.append(args)
            return b"still-staged"
        if mismatch == "content" and args[0] == "show":
            git_calls.append(args)
            return b"different"
        return original_git(repo, *args)

    monkeypatch.setattr(worker_repository, "git", mismatched_git)
    expected = (
        "deleted path remains staged"
        if mismatch == "deleted"
        else "staged content differs"
    )
    with pytest.raises(RuntimeContractError, match=expected):
        publish(worker, data, app)
    assert not any("commit" in args for args in git_calls)
    assert not any(args[0] == "push" for args in git_calls)
    assert api_calls == []
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize("failure", ["existing-pr", "created-pr"])
def test_publish_rejects_untrusted_pr_attribution_without_receipt(
    monkeypatch, tmp_path, failure
):
    existing = (
        [{"draft": False, "number": 7, "user": {"login": BOT, "id": 123}}]
        if failure == "existing-pr"
        else []
    )
    created = (
        {
            "draft": False,
            "number": 7,
            "user": {"login": "other-bot[bot]"},
            "html_url": PR_URL,
        }
        if failure == "created-pr"
        else None
    )
    worker, app, data, git_calls, api_calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=existing, write_response=created
    )
    expected = (
        "unexpected existing PR"
        if failure == "existing-pr"
        else "PR attribution mismatch"
    )
    with pytest.raises(RuntimeContractError, match=expected):
        publish(worker, data, app)
    assert sum(args[0] == "push" for args in git_calls) == (
        0 if failure == "existing-pr" else 1
    )
    writes = [
        method
        for method, _endpoint, _payload in api_calls
        if method in {"POST", "PATCH"}
    ]
    assert writes == ([] if failure == "existing-pr" else ["POST"])
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize(
    "identity",
    [
        {"login": BOT, "id": 124},
        {"login": BOT, "id": True},
        {"login": BOT},
        {"login": "other[bot]", "id": 123},
    ],
)
def test_pr_creator_identity_mismatch_fails_closed(
    monkeypatch, tmp_path, existing, identity
):
    pr = {"draft": True, "number": 7, "user": identity, "html_url": PR_URL}
    worker, app, data, git_calls, api_calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[pr] if existing else [], write_response=pr
    )
    with pytest.raises(RuntimeContractError):
        publish(worker, data, app)
    assert sum(args[0] == "push" for args in git_calls) == (0 if existing else 1)
    assert not (tmp_path / "result.json").exists()
    assert [method for method, *_ in api_calls if method in {"POST", "PATCH"}] == (
        [] if existing else ["POST"]
    )


@pytest.mark.parametrize("existing", [False, True])
def test_matching_pr_creator_produces_receipt(monkeypatch, tmp_path, existing):
    pr = {
        "draft": True,
        "number": 7,
        "user": {"login": BOT, "id": 123},
        "html_url": PR_URL,
    }
    worker, app, data, _, calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[pr] if existing else [], write_response=pr
    )
    publish(worker, data, app)
    assert (tmp_path / "result.json").exists()
    assert [method for method, *_ in calls if method in {"POST", "PATCH"}] == (
        ["PATCH"] if existing else ["POST"]
    )


def _selected_pr():
    return {
        "number": 7,
        "draft": True,
        "user": {"login": BOT, "id": 123},
        "head": {"ref": BRANCH, "repo": {"full_name": REPOSITORY}},
        "base": {"ref": "main", "repo": {"full_name": REPOSITORY}},
        "html_url": PR_URL,
    }


@pytest.mark.parametrize("bad", [None, {}, "bad", [None], [1, 2]])
def test_malformed_selection_rejected_before_push(monkeypatch, tmp_path, bad):
    worker, app, data, git_calls, calls = _publish_harness(tmp_path, monkeypatch)
    app.api = lambda *args: calls.append(args) or bad
    with pytest.raises(RuntimeContractError):
        publish(worker, data, app)
    assert not any("commit" in call or call[0] == "push" for call in git_calls)
    assert all(call[0] == "GET" for call in calls)
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("number", True),
        ("number", 0),
        ("draft", False),
        ("user", {"login": "other[bot]", "id": 124}),
        ("head", {"ref": BRANCH, "repo": {"full_name": "other/repo"}}),
        ("base", {"ref": "other", "repo": {"full_name": REPOSITORY}}),
    ],
)
def test_foreign_or_invalid_selection_rejected_before_push(
    monkeypatch, tmp_path, field, value
):
    worker, app, data, git_calls, calls = _publish_harness(tmp_path, monkeypatch)
    app.api = lambda *args: calls.append(args) or [_selected_pr() | {field: value}]
    with pytest.raises(RuntimeContractError):
        publish(worker, data, app)
    assert not any("commit" in call or call[0] == "push" for call in git_calls)
    assert all(call[0] == "GET" for call in calls)
    assert not (tmp_path / "result.json").exists()


def test_missing_corrective_pr_rejected_before_push(monkeypatch, tmp_path):
    worker, app, data, git_calls, calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[]
    )
    data["input_sha"] = "c" * 40
    with pytest.raises(RuntimeContractError, match="missing corrective"):
        publish(worker, data, app)
    assert not any("commit" in call or call[0] == "push" for call in git_calls)
    assert all(call[0] == "GET" for call in calls)
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize(
    "before,after",
    [
        ([], [_selected_pr()]),
        ([_selected_pr()], []),
        ([_selected_pr()], [_selected_pr() | {"number": 8}]),
        (
            [_selected_pr()],
            [_selected_pr() | {"user": {"login": "other[bot]", "id": 124}}],
        ),
        ([_selected_pr()], None),
    ],
)
def test_changed_selection_after_push_has_no_pr_write(
    monkeypatch, tmp_path, before, after
):
    worker, app, data, git_calls, calls = _publish_harness(tmp_path, monkeypatch)
    responses = iter([before, after])
    app.api = lambda *args: calls.append(args) or next(responses)
    with pytest.raises(RuntimeContractError):
        publish(worker, data, app)
    assert sum(call[0] == "push" for call in git_calls) == 1
    assert all(call[0] == "GET" for call in calls)
    assert not (tmp_path / "result.json").exists()


def test_corrective_same_identity_updates_same_pr(monkeypatch, tmp_path):
    pr = _selected_pr()
    worker, app, data, git_calls, calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[pr], write_response=pr
    )
    data["input_sha"] = "c" * 40
    publish(worker, data, app)
    assert sum(call[0] == "push" for call in git_calls) == 1
    assert [call[0] for call in calls] == ["GET", "GET", "PATCH"]
    assert (tmp_path / "result.json").exists()


def test_patch_response_must_match_selected_number(monkeypatch, tmp_path):
    pr = _selected_pr()
    worker, app, data, git_calls, calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[pr], write_response=pr | {"number": 8}
    )
    with pytest.raises(RuntimeContractError, match="PR attribution mismatch"):
        publish(worker, data, app)
    assert sum(call[0] == "push" for call in git_calls) == 1
    assert [call[0] for call in calls] == ["GET", "GET", "PATCH"]
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize(
    "assignment",
    [
        {
            "current_head_sha": BASE,
            "status": "CHANGES_REQUESTED",
            "completed_review_rounds": 1,
        },
        {"current_head_sha": BASE},
        {"status": "CHANGES_REQUESTED"},
        {"completed_review_rounds": 1},
        {"completed_review_rounds": True},
    ],
)
def test_missing_pr_with_current_head_or_correction_evidence_fails_before_commit(
    monkeypatch, tmp_path, assignment
):
    worker, app, data, git_calls, calls = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[]
    )
    data["context"].update(assignment)
    assert data["input_sha"] == data["context"]["base_sha"]
    with pytest.raises(RuntimeContractError, match="missing corrective PR"):
        publish(worker, data, app)
    assert not any("commit" in call or call[0] == "push" for call in git_calls)
    # Malformed boolean rounds now fail at decoding, before even PR reads.
    assert [call[0] for call in calls] == (
        [] if type(assignment.get("completed_review_rounds")) is bool else ["GET"]
    )
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize(
    "number,url",
    [
        (None, PR_URL),
        (True, PR_URL),
        (0, PR_URL),
        (-1, PR_URL),
        (7, f"https://github.com/{REPOSITORY}/pull/8"),
        (7, PR_URL + "/"),
        (7, None),
    ],
)
def test_pr_write_response_requires_positive_number_and_canonical_matching_url(
    monkeypatch, tmp_path, existing, number, url
):
    pr = _selected_pr()
    response = pr | {"number": number, "html_url": url}
    worker, app, data, git_calls, calls = _publish_harness(
        tmp_path,
        monkeypatch,
        existing_pr=[pr] if existing else [],
        write_response=response,
    )
    with pytest.raises(RuntimeContractError, match="PR attribution mismatch"):
        publish(worker, data, app)
    assert sum(call[0] == "push" for call in git_calls) == 1
    assert [call[0] for call in calls] == [
        "GET",
        "GET",
        "PATCH" if existing else "POST",
    ]
    assert not (tmp_path / "result.json").exists()
