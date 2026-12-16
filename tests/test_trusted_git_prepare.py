"""Focused unit tests for Trusted Git Prepare auto-branch provisioning."""

from types import SimpleNamespace

import pytest

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.workers.trusted_git import composition
from agent_workflow.workers.trusted_git.application.contracts import (
    GitHubHttpStatusError,
    PrepareContext,
    PrepareRequest,
)
from agent_workflow.workers.trusted_git.application.prepare import PrepareUseCase
from agent_workflow.workers.trusted_git.infrastructure.github import (
    GitHubBranchEnsurer,
    GitHubVerifier,
)

BASE_SHA = "a" * 40
NEW_SHA = "b" * 40
BRANCH = "codex/auto-01"


class FakeAppClient:
    bot_login = "builacviet-wfc-coder[bot]"
    bot_id = 352479980

    def __init__(self, handler) -> None:
        self._handler = handler
        self.calls: list[tuple[str, str, dict | None]] = []

    def api(self, method: str, path: str, payload: dict | None = None):
        self.calls.append((method, path, payload))
        return self._handler(method, path, payload)

    def identity(self) -> tuple[str, str]:
        return (
            self.bot_login,
            f"{self.bot_id}+{self.bot_login}@users.noreply.github.com",
        )


def test_prepare_round1_creates_missing_remote_branch_and_verifies():
    created = {"exists": False}

    def handler(method, path, payload):
        if method == "GET" and path == f"/repos/{REPOSITORY}/branches/codex%2Fauto-01":
            if not created["exists"]:
                raise GitHubHttpStatusError(404)
            return {"commit": {"sha": BASE_SHA}}
        if method == "GET" and path == f"/repos/{REPOSITORY}/commits/{BASE_SHA}":
            return {"sha": BASE_SHA}
        if method == "POST" and path == f"/repos/{REPOSITORY}/git/refs":
            assert payload == {"ref": f"refs/heads/{BRANCH}", "sha": BASE_SHA}
            created["exists"] = True
            return {"ref": f"refs/heads/{BRANCH}", "object": {"sha": BASE_SHA}}
        if (
            method == "GET"
            and path == f"/repos/{REPOSITORY}/compare/{BASE_SHA}...{BASE_SHA}"
        ):
            return {"status": "identical"}
        raise AssertionError(f"unexpected call: {method} {path}")

    app = FakeAppClient(handler)
    prepared = []
    use_case = PrepareUseCase(
        identity=app.identity,
        ensure_branch=GitHubBranchEnsurer({REPOSITORY}, app),
        verify=GitHubVerifier({REPOSITORY}, app),
        prepare_source=lambda ctx, sha: prepared.append((ctx, sha)),
    )
    use_case.execute(
        PrepareRequest(PrepareContext(REPOSITORY, BRANCH, BASE_SHA), BASE_SHA)
    )
    assert created["exists"] is True
    assert len(prepared) == 1
    assert app.calls[0] == (
        "GET",
        f"/repos/{REPOSITORY}/branches/codex%2Fauto-01",
        None,
    )
    assert app.calls[1] == ("GET", f"/repos/{REPOSITORY}/commits/{BASE_SHA}", None)
    assert app.calls[2] == (
        "POST",
        f"/repos/{REPOSITORY}/git/refs",
        {"ref": f"refs/heads/{BRANCH}", "sha": BASE_SHA},
    )


@pytest.mark.parametrize("race_branch_sha", [BASE_SHA, NEW_SHA])
def test_prepare_round1_handles_422_race_idempotently_and_fails_on_sha_mismatch(
    race_branch_sha,
):
    calls_to_branch = {"count": 0}

    def handler(method, path, payload):
        if method == "GET" and path == f"/repos/{REPOSITORY}/branches/codex%2Fauto-01":
            calls_to_branch["count"] += 1
            if calls_to_branch["count"] == 1:
                raise GitHubHttpStatusError(404)
            return {"commit": {"sha": race_branch_sha}}
        if method == "GET" and path == f"/repos/{REPOSITORY}/commits/{BASE_SHA}":
            return {"sha": BASE_SHA}
        if method == "POST" and path == f"/repos/{REPOSITORY}/git/refs":
            raise GitHubHttpStatusError(422)
        if (
            method == "GET"
            and path == f"/repos/{REPOSITORY}/compare/{BASE_SHA}...{BASE_SHA}"
        ):
            return {"status": "identical"}
        raise AssertionError(f"unexpected call: {method} {path}")

    app = FakeAppClient(handler)
    prepared = []
    use_case = PrepareUseCase(
        identity=app.identity,
        ensure_branch=GitHubBranchEnsurer({REPOSITORY}, app),
        verify=GitHubVerifier({REPOSITORY}, app),
        prepare_source=lambda ctx, sha: prepared.append((ctx, sha)),
    )
    request = PrepareRequest(PrepareContext(REPOSITORY, BRANCH, BASE_SHA), BASE_SHA)
    if race_branch_sha == BASE_SHA:
        use_case.execute(request)
        assert len(prepared) == 1
    else:
        with pytest.raises(RuntimeContractError, match="stale or does not match"):
            use_case.execute(request)
        assert prepared == []


def test_prepare_round1_fails_closed_when_base_sha_missing():
    def handler(method, path, payload):
        if method == "GET" and path == f"/repos/{REPOSITORY}/branches/codex%2Fauto-01":
            raise GitHubHttpStatusError(404)
        if method == "GET" and path == f"/repos/{REPOSITORY}/commits/{BASE_SHA}":
            raise GitHubHttpStatusError(404)
        raise AssertionError(f"unexpected call: {method} {path}")

    app = FakeAppClient(handler)
    prepared = []
    use_case = PrepareUseCase(
        identity=app.identity,
        ensure_branch=GitHubBranchEnsurer({REPOSITORY}, app),
        verify=GitHubVerifier({REPOSITORY}, app),
        prepare_source=lambda ctx, sha: prepared.append((ctx, sha)),
    )
    with pytest.raises(RuntimeContractError, match="base_sha does not exist"):
        use_case.execute(
            PrepareRequest(PrepareContext(REPOSITORY, BRANCH, BASE_SHA), BASE_SHA)
        )
    assert prepared == []
    assert not any(m == "POST" for m, _, _ in app.calls)


def test_prepare_corrective_round_does_not_create_missing_branch():
    def handler(method, path, payload):
        if method == "GET" and path == f"/repos/{REPOSITORY}/branches/codex%2Fauto-01":
            raise GitHubHttpStatusError(404)
        raise AssertionError(f"unexpected call: {method} {path}")

    app = FakeAppClient(handler)
    prepared = []
    use_case = PrepareUseCase(
        identity=app.identity,
        ensure_branch=GitHubBranchEnsurer({REPOSITORY}, app),
        verify=GitHubVerifier({REPOSITORY}, app),
        prepare_source=lambda ctx, sha: prepared.append((ctx, sha)),
    )
    with pytest.raises(GitHubHttpStatusError) as err:
        use_case.execute(
            PrepareRequest(PrepareContext(REPOSITORY, BRANCH, BASE_SHA), NEW_SHA)
        )
    assert err.value.status_code == 404
    assert prepared == []
    assert not any(m == "POST" for m, _, _ in app.calls)


@pytest.mark.parametrize("protected_branch", ["main", "master"])
def test_branch_ensurer_never_creates_or_modifies_main_or_master(protected_branch):
    app = FakeAppClient(lambda *_args: pytest.fail("API should not be called"))
    ensurer = GitHubBranchEnsurer({REPOSITORY}, app)
    with pytest.raises(RuntimeAdmissionError, match="not authorized"):
        ensurer(REPOSITORY, protected_branch, BASE_SHA)
    assert app.calls == []


def test_composition_create_prepare_wires_branch_ensurer(tmp_path, monkeypatch):
    fake_app = SimpleNamespace(identity=lambda: ("bot", "bot@example.com"))
    monkeypatch.setattr(
        composition,
        "GitWorkspace",
        lambda app, root: SimpleNamespace(prepare=lambda *_: None),
    )
    use_case = composition.create_prepare(fake_app, tmp_path)
    assert isinstance(use_case._ensure_branch, GitHubBranchEnsurer)
