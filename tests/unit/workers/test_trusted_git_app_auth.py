"""Deterministic trusted GitHub App authentication regressions."""

import base64
import json
import subprocess

import pytest

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.workers.trusted_git.infrastructure import (
    repository as worker_repository,
)
from agent_workflow.workers.trusted_git.infrastructure.app_auth import (
    REPOSITORY,
    AppVerifier,
    GitHubApp,
)
from tests.policy.test_trusted_git_boundary import prepare

BOT = "fixture-app[bot]"
SLUG = "fixture-app"
BASE = "a" * 40
HEAD = "b" * 40


class Transport:
    def __init__(self, now):
        self.calls = []
        self.now = now
        self.slug = SLUG
        self.head = HEAD
        self.compare_status = "ahead"
        self.bot_login = BOT

    def __call__(self, method, endpoint, token, payload=None):
        self.calls.append((method, endpoint, payload))
        if endpoint == "/app":
            return {"id": 1, "slug": self.slug}
        if endpoint.endswith("/installation"):
            return {"id": 2, "app_id": 1, "suspended_at": None}
        if endpoint.endswith("/access_tokens"):
            from datetime import datetime, timezone

            return {
                "token": "synthetic-only",
                "expires_at": datetime.fromtimestamp(
                    self.now[0] + 3600, timezone.utc
                ).isoformat(),
            }
        if endpoint == "/users/" + BOT:
            return {"id": 123, "login": self.bot_login, "type": "Bot"}
        if "/branches/" in endpoint:
            return {"commit": {"sha": self.head}}
        if "/compare/" in endpoint:
            return {"status": self.compare_status}
        return None


@pytest.fixture
def app(tmp_path):
    secret = tmp_path / ".secret"
    secret.mkdir()
    pem = secret / "fixture.pem"
    pem.write_text("not a real key")
    now = [1000]
    transport = Transport(now)
    client = GitHubApp(
        1,
        2,
        pem,
        SLUG,
        123,
        transport=transport,
        signer=lambda *args: b"signature",
        clock=lambda: now[0],
    )
    return client, transport, now


def test_jwt_cache_refresh_scope_and_identity(app):
    client, transport, now = app
    claims = json.loads(base64.urlsafe_b64decode(client.jwt().split(".")[1] + "=="))
    assert claims == {"iat": 940, "exp": 1540, "iss": "1"}
    assert client.token() == "synthetic-only"
    assert client.token() == "synthetic-only"
    assert len(transport.calls) == 3
    assert transport.calls[-1][2] == {
        "repositories": ["agent-workflow"],
        "permissions": {"contents": "write", "pull_requests": "write"},
    }
    assert client.identity() == (BOT, "123+" + BOT + "@users.noreply.github.com")
    now[0] += 3500
    client.token()
    assert (
        sum(endpoint.endswith("/access_tokens") for _, endpoint, _ in transport.calls)
        == 2
    )
    client.revoke()
    assert client._token == ""


def test_app_identity_and_stale_sha_fail_closed(app):
    client, transport, _ = app
    transport.slug = "wrong-app"
    with pytest.raises(RuntimeContractError):
        client.token()
    transport.slug = SLUG
    verifier = AppVerifier(client)
    verifier(REPOSITORY, "codex/test", BASE, HEAD)
    assert (
        transport.calls[-2][1]
        == "/repos/builacviet/agent-workflow/branches/codex%2Ftest"
    )
    with pytest.raises(RuntimeContractError):
        verifier(REPOSITORY, "codex/test", BASE, BASE)
    transport.compare_status = "behind"
    with pytest.raises(RuntimeContractError, match="not an ancestor"):
        verifier(REPOSITORY, "codex/test", BASE, HEAD)
    calls_before_rejection = list(transport.calls)
    for repository in ("other/repository", "builacviet/techlead-review-poc"):
        with pytest.raises(RuntimeAdmissionError, match="repository is not authorized"):
            verifier(repository, "codex/test", BASE, HEAD)
        assert transport.calls == calls_before_rejection


@pytest.mark.parametrize("ids", [(True, 2), (0, 2), (1, -2), ("1", 2)])
def test_invalid_app_ids(app, ids):
    with pytest.raises(RuntimeAdmissionError):
        GitHubApp(*ids, app[0].pem, SLUG, 123)


def test_app_requires_secret_pem_file(app, tmp_path):
    outside = tmp_path / "outside.pem"
    outside.write_text("synthetic key")
    assert GitHubApp(1, 2, outside, SLUG, 123).pem == outside.resolve()

    inside = tmp_path / "agent_workflow" / "inside.pem"
    inside.parent.mkdir(parents=True)
    inside.write_text("synthetic key")
    with pytest.raises(
        RuntimeAdmissionError, match="PEM must be a .pem file outside agent_workflow"
    ):
        GitHubApp(1, 2, inside, SLUG, 123)


def test_app_bot_identity_mismatch_is_contract_error(app):
    client, transport, _ = app
    transport.bot_login = "other-bot[bot]"
    with pytest.raises(RuntimeContractError, match="bot identity mismatch"):
        client.identity()


def test_malformed_and_expired_installation_tokens(app):
    client, transport, _ = app
    original = transport.__call__

    def broken(method, endpoint, token, payload=None):
        if endpoint.endswith("/access_tokens"):
            return {"token": "synthetic", "expires_at": "1970-01-01T00:00:00Z"}
        return original(method, endpoint, token, payload)

    client.transport = broken
    with pytest.raises(RuntimeContractError, match="invalid installation"):
        client.token()


@pytest.mark.parametrize("nested_error", [RuntimeExecutionError, RuntimeContractError])
def test_request_json_sanitizes_nested_runtime_errors(monkeypatch, nested_error):
    import agent_workflow.workers.trusted_git.infrastructure.app_auth as module

    def fail(_data):
        raise nested_error("private synthetic detail")

    monkeypatch.setattr(module, "_run_http_worker", fail)
    with pytest.raises(RuntimeExecutionError) as error:
        module.request_json("GET", "/app", "synthetic-token")
    assert str(error.value) == (
        "GitHub App request failed or timed out; reconciliation required"
    )
    assert error.value.__suppress_context__
    assert "private" not in str(error.value)


def test_request_json_rejects_invalid_endpoint_as_admission_error(monkeypatch):
    import agent_workflow.workers.trusted_git.infrastructure.app_auth as module

    monkeypatch.setattr(
        module, "_run_http_worker", lambda *_args: pytest.fail("transport was called")
    )
    with pytest.raises(RuntimeAdmissionError, match="invalid GitHub endpoint"):
        module.request_json("GET", "//evil.invalid", "synthetic-token")


def test_app_http_error_never_exposes_token(monkeypatch):
    import agent_workflow.workers.trusted_git.infrastructure.app_auth as module

    def fail(data):
        raise OSError("secret synthetic-token")

    monkeypatch.setattr(module, "_run_http_worker", fail)
    with pytest.raises(RuntimeExecutionError) as error:
        module.request_json("GET", "/app", "synthetic-token")
    assert "synthetic-token" not in str(error.value)


def test_http_worker_nonzero_exit_is_runtime_execution_error(monkeypatch):
    import agent_workflow.workers.trusted_git.infrastructure.app_auth as module

    class Process:
        returncode = 1

        def poll(self):
            return self.returncode

        def communicate(self, *_args, **_kwargs):
            return b"private synthetic output", None

    monkeypatch.setattr(module.subprocess, "Popen", lambda *args, **kwargs: Process())
    with pytest.raises(RuntimeExecutionError, match="GitHub App request failed"):
        module._run_http_worker(b"synthetic request")


def test_http_worker_termination_failure_is_runtime_contract_error():
    from agent_workflow.workers.trusted_git.infrastructure.app_auth import (
        _stop_http_worker,
    )

    class Process:
        killed = False

        def poll(self):
            return None

        def kill(self):
            self.killed = True

        def communicate(self, **_kwargs):
            raise subprocess.TimeoutExpired("synthetic-http-worker", 5)

    process = Process()
    with pytest.raises(
        RuntimeContractError,
        match="HTTP worker termination unconfirmed; reconciliation required",
    ):
        _stop_http_worker(process)
    assert process.killed


def test_signing_failure_is_runtime_execution_error(monkeypatch, app):
    import agent_workflow.workers.trusted_git.infrastructure.app_auth as module

    def fail(*_args, **_kwargs):
        raise OSError("private synthetic signer output")

    monkeypatch.setattr(module.subprocess, "run", fail)
    with pytest.raises(
        RuntimeExecutionError, match="GitHub App signing failed"
    ) as error:
        module.sign_rs256(b"synthetic data", app[0].pem)
    assert error.value.__suppress_context__
    assert "private" not in str(error.value)


@pytest.mark.parametrize(
    "slug,bot_id",
    [
        (None, 123),
        ("", 123),
        ("Bad Slug", 123),
        ("-bad", 123),
        ("ok", 0),
        ("ok", True),
        ("ok", "123"),
    ],
)
def test_invalid_expected_identity_rejected_before_authentication(app, slug, bot_id):
    client, transport, _ = app
    with pytest.raises(RuntimeAdmissionError):
        GitHubApp(1, 2, client.pem, slug, bot_id, transport=transport)
    assert transport.calls == []


@pytest.mark.parametrize(
    "endpoint,response",
    [
        ("/app", {"id": True, "slug": SLUG}),
        ("/app", {"id": 1, "slug": "other"}),
        ("installation", {"id": 3, "app_id": 1, "suspended_at": None}),
        ("installation", {"id": 2, "app_id": 2, "suspended_at": None}),
        ("installation", {"id": 2, "app_id": 1}),
        ("installation", {"id": 2, "app_id": 1, "suspended_at": "now"}),
        ("/users/" + BOT, {"id": 124, "login": BOT, "type": "Bot"}),
        ("/users/" + BOT, {"id": True, "login": BOT, "type": "Bot"}),
        ("/users/" + BOT, {"id": 123, "login": BOT, "type": "User"}),
    ],
)
def test_remote_identity_mismatch_rejected(app, endpoint, response):
    client, transport, _ = app

    def altered(method, path, token, payload=None):
        if path.endswith(endpoint):
            return response
        return transport(method, path, token, payload)

    client.transport = altered
    with pytest.raises(RuntimeContractError):
        client.identity()


@pytest.mark.parametrize("expected_id", [123, 999])
def test_prepare_checks_bot_identity_before_git_and_snapshot(
    app, tmp_path, monkeypatch, expected_id
):
    import agent_workflow.workers.trusted_git.composition as worker

    client, transport, _ = app
    client.bot_id = expected_id
    calls = []
    monkeypatch.setattr(worker, "ROOT", tmp_path, raising=False)

    def git(_repo, *args):
        calls.append(("git", args))
        return HEAD.encode() if args == ("rev-parse", "FETCH_HEAD") else b""

    monkeypatch.setattr(worker_repository, "git", git)
    monkeypatch.setattr(
        worker_repository, "git_auth", lambda *_args: calls.append(("fetch",))
    )
    monkeypatch.setattr(
        worker_repository, "snapshot", lambda *_args: calls.append(("snapshot",))
    )
    data = {
        "context": {"repository": REPOSITORY, "branch": "codex/test", "base_sha": BASE},
        "input_sha": HEAD,
    }
    if expected_id != 123:
        with pytest.raises(RuntimeContractError, match="bot identity mismatch"):
            prepare(worker, data, client)
        assert calls == []
        assert not (tmp_path / "repo").exists()
        assert not (tmp_path / "source").exists()
    else:
        prepare(worker, data, client)
        assert any(call[0] == "fetch" for call in calls)
        assert any(call[0] == "snapshot" for call in calls)
        assert (tmp_path / "source").is_dir()
    assert any(endpoint == "/users/" + BOT for _, endpoint, _ in transport.calls)


def test_worker_independently_validates_local_credentials_before_authentication(
    app, monkeypatch
):
    from unittest.mock import Mock

    from agent_workflow.workers.trusted_git.infrastructure import app_auth

    client, transport, _ = app
    validate = Mock(wraps=app_auth.validate_worker_app_credentials)
    monkeypatch.setattr(app_auth, "validate_worker_app_credentials", validate)
    worker = GitHubApp(1, 2, client.pem, SLUG, 123, transport=transport)
    validate.assert_called_once_with(1, 2, client.pem, SLUG, 123)
    assert worker.pem == client.pem.resolve(strict=True)
    assert transport.calls == []
    client.pem.unlink()
    with pytest.raises(FileNotFoundError):
        GitHubApp(1, 2, client.pem, SLUG, 123, transport=transport)
    assert validate.call_count == 2
    assert transport.calls == []


def test_app_verifier_uses_injected_base_without_duplicate_state(app):
    from agent_workflow.workers.trusted_git.infrastructure.github import GitHubVerifier

    client, transport, _ = app
    verifier = AppVerifier(client)
    assert AppVerifier._get is GitHubVerifier._get
    assert not hasattr(verifier, "app")
    verifier(REPOSITORY, "codex/test", BASE, HEAD)
    assert transport.calls[-2][1].endswith("branches/codex%2Ftest")
    assert transport.calls[-1][1].endswith(f"compare/{BASE}...{HEAD}")


def test_http_worker_surfaces_numeric_http_status_without_leaking_body(monkeypatch):
    import json
    from io import BytesIO
    from urllib.error import HTTPError

    import agent_workflow.workers.trusted_git.infrastructure.app_auth as app_auth
    import agent_workflow.workers.trusted_git.infrastructure.http_transport as transport
    from agent_workflow.workers.trusted_git.application.contracts import (
        GitHubHttpStatusError,
    )

    def raise_http_error(*_args, **_kwargs):
        raise HTTPError(
            url="https://api.github.com/repos/builacviet/agent-workflow/branches/codex%2Fauto-01",
            code=404,
            msg="Not Found",
            hdrs={"X-Secret-Header": "secret-val"},
            fp=BytesIO(b'{"message":"secret-body"}'),
        )

    monkeypatch.setattr(transport, "request", raise_http_error)
    monkeypatch.setattr(
        transport.sys,
        "stdin",
        type(
            "Stdin",
            (),
            {
                "buffer": BytesIO(
                    json.dumps(
                        {
                            "method": "GET",
                            "endpoint": "/repos/builacviet/agent-workflow/branches/codex%2Fauto-01",
                            "token": "secret-token",
                            "payload": None,
                        }
                    ).encode()
                )
            },
        )(),
    )
    out = BytesIO()
    monkeypatch.setattr(transport.sys, "stdout", type("Stdout", (), {"buffer": out})())
    with pytest.raises(SystemExit) as exit_info:
        transport.main()
    assert exit_info.value.code == 2
    assert out.getvalue() == b'{"http_status": 404}'

    class StatusProcess:
        returncode = 2

        def poll(self):
            return 2

        def communicate(self, *_args, **_kwargs):
            return b'{"http_status": 422}', None

    monkeypatch.setattr(
        app_auth.subprocess, "Popen", lambda *args, **kwargs: StatusProcess()
    )
    with pytest.raises(GitHubHttpStatusError) as err:
        app_auth.request_json(
            "POST", "/repos/builacviet/agent-workflow/git/refs", "secret-token", {}
        )
    assert err.value.status_code == 422
    assert err.value.__suppress_context__
    assert "secret-token" not in str(err.value)
    assert "secret-body" not in str(err.value)
