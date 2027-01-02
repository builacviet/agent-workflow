"""Unit tests for non-silent error logging, secret redaction, and container failure diagnostics."""

from __future__ import annotations

import asyncio
import http.client
import io
import json
import logging
import subprocess
import threading
import time
from contextlib import contextmanager, nullcontext
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.app_config import AppConfig, ResolvedControllerSettings
from agent_workflow.application.ci.dtos import CiTrackedTaskSnapshot
from agent_workflow.application.ci.use_cases import reconcile_ci
from agent_workflow.application.ci.use_cases.reconcile_ci import ReconcileCiUseCase
from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.dispatch.run_dispatch_pass import RunDispatchPassUseCase
from agent_workflow.application.exceptions import (
    DispatchCleanupUnconfirmedError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.application.review.bundle import ReviewExecutionRequest
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.application.webhook.receive_webhook import ReceiveWebhookUseCase
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    encode_request,
)
from agent_workflow.domain.ci_evidence import WebhookNotification
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CredentialSettings,
)
from agent_workflow.infrastructure.config.resolved_controller import (
    GitHubSettings,
    WorkerSettings,
    WorkerTaskSettings,
)
from agent_workflow.infrastructure.logging.structured_logger import JsonlFormatter
from agent_workflow.infrastructure.review.docker_reviewer import (
    EphemeralDockerReviewExecutor,
)
from agent_workflow.infrastructure.runtime import docker_runtime, sandbox
from agent_workflow.infrastructure.runtime.docker_runtime import DockerRuntime
from agent_workflow.infrastructure.runtime.failure_diagnostics import (
    record_container_failure,
    sanitize_stderr_tail,
)
from agent_workflow.infrastructure.runtime.sandbox import SandboxManager
from agent_workflow.interfaces.cli import (
    ci_controller,
    dispatch_controller,
    review_controller,
)
from agent_workflow.interfaces.mcp.auth0_oauth import (
    Auth0Config,
    Auth0TokenVerifier,
    _sanitize_oauth_error,
)
from agent_workflow.interfaces.webhook.github_receiver import GitHubWebhookReceiver
from agent_workflow.interfaces.webhook.http_server import WebhookHTTPServer
from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent import (
    ExecuteAgent,
)
from agent_workflow.workers.agent_runtime.infrastructure import (
    agy_executor,
    codex_executor,
    gemini_executor,
)
from agent_workflow.workers.agent_runtime.interfaces import cli as agent_cli
from agent_workflow.workers.agent_runtime.interfaces import main as agent_main
from agent_workflow.workers.trusted_git.infrastructure import (
    http_transport,
)

SECRET_DSN = "postgresql+psycopg://wf_user:SecretPass999@db.internal:5432/wfc"
SECRET_GH = "ghp_CanarySecretToken123456789"
SECRET_SK = "sk-proj-CanarySecretKey123456789"
SECRET_BEARER = "Bearer SuperSecretBearerCanary999"
SECRET_PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAsecret\n-----END RSA PRIVATE KEY-----"


def _assert_no_secrets(text: str) -> None:
    for fragment in (
        "SecretPass999",
        SECRET_GH,
        SECRET_SK,
        "SuperSecretBearerCanary999",
        "MIIEowIBAAKCAQEAsecret",
    ):
        assert fragment not in text


# ---------------------------------------------------------------------------
# AC-01: Non-silent except Exception logging across Controller, MCP, Webhook, Workers
# ---------------------------------------------------------------------------


def test_reconcile_ci_logs_warning_when_repair_limit_notification_fails(
    caplog, monkeypatch
):
    reader = Mock()
    reader.pending_events.return_value = [
        WebhookNotification(
            "12345678-1234-1234-1234-123456789abc",
            "workflow_run",
            "completed",
            "builacviet/agent-workflow",
            17,
            44,
            "a" * 40,
        )
    ]
    reader.tracked.return_value = (
        CiTrackedTaskSnapshot("T-CI-LOG", 21, "a" * 40, "BLOCKED", 2),
    )
    reader.previous_failure.return_value = False
    reader.pr_closure_targets.return_value = ()
    checks = Mock(installation_id=17)
    recorder, acknowledger, leadership = Mock(), Mock(), Mock()
    leadership.acquired_scope.side_effect = lambda: contextmanager(lambda: (yield))()
    notifier = Mock()
    notifier.notify.side_effect = RuntimeError(f"notify failed {SECRET_DSN}")
    monkeypatch.setattr(
        reconcile_ci,
        "verify_ci",
        Mock(return_value=SimpleNamespace(verdict="FAILURE", reason="CI_FAIL")),
    )

    uc = ReconcileCiUseCase(
        reader,
        checks,
        recorder=recorder,
        acknowledger=acknowledger,
        leadership=leadership,
        installation_id=17,
        repair_requester=Mock(),
        notifier=notifier,
    )
    caplog.set_level(logging.WARNING)
    observations = uc.execute()
    assert len(observations) == 1

    records = [
        r for r in caplog.records if "ci_repair_limit_notification_failed" in r.message
    ]
    assert len(records) == 1
    rec = records[0]
    assert rec.levelno == logging.WARNING
    assert rec.error_type == "RuntimeError"  # type: ignore[attr-defined]
    assert rec.task_id == "T-CI-LOG"  # type: ignore[attr-defined]
    _assert_no_secrets(rec.message)
    assert "[REDACTED]" in rec.message


def test_run_dispatch_pass_logs_cleanup_and_notification_failures(caplog):
    leadership = Mock()
    leadership.try_acquire.return_value = True
    leadership.is_held.return_value = True
    dispatch = Mock()
    claim = DispatchClaim(
        dispatch_id="d" * 32,
        task_id="T-DISP-LOG",
        input_sha="a" * 40,
        deadline=9_999_999_999.0,
        round_number=0,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    dispatch.claim.return_value = claim
    assignment = Mock()
    assignment.get_coder_assignment.return_value = {
        "task_id": "T-DISP-LOG",
        "status": "READY",
        "completed_review_rounds": 0,
        "base_sha": "a" * 40,
        "current_head_sha": None,
    }
    agent_execution = Mock()
    agent_execution.execute.return_value = SimpleNamespace(head_sha="b" * 40)
    agent_execution.release_engine.side_effect = OSError(f"pin error {SECRET_GH}")

    uc = RunDispatchPassUseCase(leadership, dispatch, assignment, agent_execution)
    caplog.set_level(logging.ERROR)
    with pytest.raises(DispatchCleanupUnconfirmedError):
        uc.execute({"T-DISP-LOG"}, 60)

    cleanup_records = [
        r for r in caplog.records if "dispatch_cleanup_unconfirmed" in r.message
    ]
    assert len(cleanup_records) == 1
    rec = cleanup_records[0]
    assert rec.levelno == logging.ERROR
    assert rec.error_type == "OSError"  # type: ignore[attr-defined]
    assert rec.task_id == "T-DISP-LOG"  # type: ignore[attr-defined]
    assert rec.dispatch_id == "d" * 32  # type: ignore[attr-defined]
    _assert_no_secrets(rec.message)
    assert "[REDACTED_TOKEN]" in rec.message


def test_ci_dispatch_review_cli_controllers_log_unexpected_exceptions_redacted(
    caplog, monkeypatch, capsys
):
    monkeypatch.setenv("PG_RUNTIME_DSN", SECRET_DSN)
    monkeypatch.setenv("WFC_CI_GATE_REQUIRED", "1")

    settings = ResolvedControllerSettings(
        app_config=AppConfig(pg_runtime_dsn=SECRET_DSN),
        controller=GitHubSettings(
            app_id=1,
            installation_id=2,
            app_slug="ctrl",
            bot_id=3,
            pem="/tmp/ctrl.pem",
        ),
        worker=WorkerSettings(
            repository="builacviet/agent-workflow",
            scratch="",
            tasks={
                "T-1": WorkerTaskSettings(
                    worktree="/tmp/wt",
                    write_paths=("src",),
                    handoff_path="docs/handoff.md",
                )
            },
            timeout_seconds=60,
        ),
    )

    caplog.set_level(logging.ERROR)

    # 1. ci_controller unexpected Exception
    failing_ci = Mock()
    failing_ci.execute.side_effect = RuntimeError(f"ci boom {SECRET_SK}")
    with pytest.raises(SystemExit) as ci_exit:
        ci_controller.run_ci_command(
            ci_once=True,
            ci_watch=False,
            dispatch_once=False,
            acknowledge=None,
            reconciled=False,
            prepare=lambda: settings,
            compose=lambda _cfg: nullcontext(failing_ci),
            log_scope=nullcontext,
        )
    assert ci_exit.value.code == 1
    ci_recs = [r for r in caplog.records if r.msg == "ci_cli_failure"]
    assert len(ci_recs) == 1
    assert ci_recs[0].error_type == "RuntimeError"  # type: ignore[attr-defined]
    assert "[REDACTED_TOKEN]" in ci_recs[0].error_detail  # type: ignore[attr-defined]
    _assert_no_secrets(ci_recs[0].error_detail)  # type: ignore[attr-defined]

    # 2. dispatch_controller unexpected Exception
    caplog.clear()
    failing_dispatch = Mock()
    failing_dispatch.execute.side_effect = RuntimeError(f"disp boom {SECRET_DSN}")
    with pytest.raises(SystemExit) as disp_exit:
        dispatch_controller.run_dispatch_command(
            once=True,
            acknowledge=None,
            reconciled=False,
            prepare=lambda: settings,
            compose=lambda _cfg: nullcontext(failing_dispatch),
        )
    assert disp_exit.value.code == 1
    disp_recs = [r for r in caplog.records if "dispatch_cli_failed" in r.message]
    assert len(disp_recs) == 1
    assert disp_recs[0].error_type == "RuntimeError"  # type: ignore[attr-defined]
    _assert_no_secrets(disp_recs[0].message)
    assert "[REDACTED]" in disp_recs[0].message

    # 3. review_controller unexpected Exception
    caplog.clear()
    failing_review = Mock()
    failing_review.execute.side_effect = RuntimeError(f"rev boom {SECRET_GH}")
    with pytest.raises(SystemExit) as rev_exit:
        review_controller.run_review_command(
            prepare=lambda: settings,
            compose=lambda _cfg: nullcontext(failing_review),
        )
    assert rev_exit.value.code == 1
    rev_recs = [r for r in caplog.records if "review_cli_failed" in r.message]
    assert len(rev_recs) == 1
    assert rev_recs[0].error_type == "RuntimeError"  # type: ignore[attr-defined]
    _assert_no_secrets(rev_recs[0].message)
    assert "[REDACTED_TOKEN]" in rev_recs[0].message
    _assert_no_secrets(capsys.readouterr().err)


def test_auth0_oauth_logs_all_except_exception_paths_without_leaking_tokens(
    caplog, monkeypatch
):
    config = Auth0Config(
        issuer="https://example.us.auth0.com/",
        resource="https://test.example.org/mcp",
        allowed_sub="auth0|owner",
        client_id="https://chatgpt.com/oauth/client.json",
        scope="wfc:workflow",
    )
    verifier = Auth0TokenVerifier(config)
    monkeypatch.delenv("WFC_AUTH0_DIAGNOSTICS", raising=False)
    caplog.set_level(logging.WARNING, logger="agent_workflow.auth0_oauth")

    # 1. jwt_header failure (non-base64 header triggers PyJWT/ValueError/Exception)
    monkeypatch.setattr(
        "agent_workflow.interfaces.mcp.auth0_oauth.jwt.get_unverified_header",
        Mock(side_effect=RuntimeError(f"bad header {SECRET_BEARER}")),
    )
    assert asyncio.run(verifier.verify_token("a.b.c")) is None

    # 2. jwks_unavailable failure
    monkeypatch.setattr(
        "agent_workflow.interfaces.mcp.auth0_oauth.jwt.get_unverified_header",
        lambda _t: {"alg": "RS256", "kid": "k1"},
    )
    verifier._fetch_jwks = Mock(side_effect=OSError(f"jwks error {SECRET_DSN}"))
    assert asyncio.run(verifier.verify_token("a.b.c")) is None

    # 3. jwt_decode_error failure
    verifier._jwks = {"k1": object()}
    verifier._expires_at = verifier.clock() + 300
    monkeypatch.setattr(
        "agent_workflow.interfaces.mcp.auth0_oauth.jwt.decode",
        Mock(side_effect=RuntimeError(f"decode error {SECRET_SK}")),
    )
    assert asyncio.run(verifier.verify_token("a.b.c")) is None

    # 4. access_token_error failure
    monkeypatch.setattr(
        "agent_workflow.interfaces.mcp.auth0_oauth.jwt.decode",
        lambda *_a, **_kw: {
            "sub": "auth0|owner",
            "scope": "wfc:workflow",
            "azp": "https://chatgpt.com/oauth/client.json",
            "exp": "not-an-int",
        },
    )
    assert asyncio.run(verifier.verify_token("a.b.c")) is None

    exc_logs = [r for r in caplog.records if "auth0_oauth_exception" in r.message]
    assert len(exc_logs) == 4
    joined = "\n".join(r.message for r in exc_logs)
    assert "code=jwt_header" in joined
    assert "code=jwks_unavailable" in joined
    assert "code=jwt_decode_error" in joined
    assert "code=access_token_error" in joined
    _assert_no_secrets(joined)

    long_jwt = "eyJhbGciOiJSUzI1NiJ9." + ("a" * 180) + "." + ("b" * 120)
    sanitized_long = _sanitize_oauth_error(
        RuntimeError(("prefix " * 30) + long_jwt + " suffix")
    )
    assert "eyJhbGciOiJSUzI1NiJ9" not in sanitized_long
    assert ("a" * 180) not in sanitized_long


def test_webhook_http_server_logs_unexpected_exception_without_request_leaks(caplog):
    import hmac

    class ExplodingInbox:
        def record(self, notification, digest):
            raise RuntimeError(f"unexpected db error {SECRET_DSN}")

    receiver = GitHubWebhookReceiver(
        use_case=ReceiveWebhookUseCase(inbox=ExplodingInbox()),
        secret=b"z" * 32,
        installation_id=17,
    )
    body = json.dumps(
        {
            "action": "synchronize",
            "repository": {"full_name": "builacviet/agent-workflow"},
            "installation": {"id": 17},
            "number": 42,
            "pull_request": {"head": {"sha": "a" * 40}},
        }
    ).encode()
    headers = {
        "X-Hub-Signature-256": "sha256=" + hmac.digest(b"z" * 32, body, "sha256").hex(),
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": "12345678-1234-1234-1234-123456789abc",
    }
    server = WebhookHTTPServer(("127.0.0.1", 0), receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    caplog.set_level(logging.ERROR)
    try:
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_address[1], timeout=3
        )
        conn.request("POST", "/webhooks/github", body, headers)
        resp = conn.getresponse()
        resp.read()
        conn.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()

    assert resp.status == 500
    logs = [r for r in caplog.records if "webhook_request_failed" in r.message]
    assert len(logs) == 1
    assert logs[0].error_type == "RuntimeError"  # type: ignore[attr-defined]
    _assert_no_secrets(logs[0].message)
    assert "[REDACTED]" in logs[0].message


def test_agent_runtime_execute_agent_main_and_http_transport_log_exceptions(
    caplog, monkeypatch
):
    caplog.set_level(logging.ERROR)

    # 1. ExecuteAgent
    req = ExecuteAgentRequest(
        WIRE_VERSION,
        "a" * 32,
        "b" * 40,
        AgentSpec("codex", "openai", "gpt-5.4", None),
        "dev",
        "prompt",
        time.time() + 60,
    )
    bad_executor = Mock()
    bad_executor.execute.side_effect = ValueError(f"exec err {SECRET_SK}")
    with pytest.raises(RuntimeExecutionError, match="agent execution failed"):
        ExecuteAgent(bad_executor, clock=lambda: req.deadline - 30).execute(req)
    exec_logs = [r for r in caplog.records if "agent_execution_failed" in r.message]
    assert len(exec_logs) == 1
    assert exec_logs[0].error_type == "ValueError"  # type: ignore[attr-defined]
    _assert_no_secrets(exec_logs[0].message)

    # 2. agent_runtime.interfaces.main
    caplog.clear()
    failing_use_case = Mock()
    failing_use_case.execute.side_effect = RuntimeError(f"main boom {SECRET_BEARER}")
    errors = io.StringIO()
    rc = agent_main.main(
        use_case=failing_use_case,
        stdin=io.StringIO(encode_request(req)),
        stdout=io.StringIO(),
        stderr=errors,
    )
    assert rc == 1
    assert errors.getvalue() == "agent runtime failed\n"
    main_logs = [r for r in caplog.records if "agent_runtime_failed" in r.message]
    assert len(main_logs) == 1
    assert main_logs[0].error_type == "RuntimeError"  # type: ignore[attr-defined]
    _assert_no_secrets(main_logs[0].message)

    # 3. trusted_git http_transport
    caplog.clear()
    monkeypatch.setattr(
        http_transport,
        "request",
        Mock(side_effect=RuntimeError(f"transport boom {SECRET_GH}")),
    )
    stdin_payload = json.dumps(
        {
            "method": "GET",
            "endpoint": "/repos/builacviet/agent-workflow/pulls?token=inline-secret",
            "token": "top-secret-bearer-token",
            "payload": None,
        }
    ).encode()
    monkeypatch.setattr(
        http_transport.sys,
        "stdin",
        SimpleNamespace(buffer=BytesIO(stdin_payload)),
    )
    with pytest.raises(SystemExit) as exit_info:
        http_transport.main()
    assert exit_info.value.code == 1
    http_logs = [r for r in caplog.records if "http_transport_failed" in r.message]
    assert len(http_logs) == 1
    assert http_logs[0].error_type == "RuntimeError"  # type: ignore[attr-defined]
    assert "top-secret-bearer-token" not in http_logs[0].message
    assert "inline-secret" not in http_logs[0].message
    _assert_no_secrets(http_logs[0].message)


# ---------------------------------------------------------------------------
# AC-02 & AC-03: container_failed events, stderr_tail, and redacted failure logs
# ---------------------------------------------------------------------------


def test_sanitize_stderr_tail_bounds_length_and_redacts_secrets():
    raw = (
        f"noise {'x' * 700}\n"
        f"{SECRET_PEM}\n{SECRET_DSN}\n{SECRET_BEARER}\n{SECRET_GH}\n{SECRET_SK}\n"
        "final traceback line"
    )
    tail = sanitize_stderr_tail(raw, max_length=250)
    assert len(tail) <= 250
    assert " ... " in tail
    assert tail.startswith("noise")
    assert "final traceback line" in tail
    assert "\n" not in tail
    _assert_no_secrets(tail)
    assert "[REDACTED" in tail


def test_failure_diagnostics_writes_redacted_bounded_artifact_and_prunes(
    tmp_path: Path,
):
    logger = logging.getLogger("agent_workflow.test.failure_diag")
    for idx in range(5):
        artifact = record_container_failure(
            logger,
            task_id="SH-06-2",
            dispatch_id="f" * 32,
            phase="code",
            returncode=1,
            duration_ms=123.4,
            stderr_tail=f"stderr {idx} {SECRET_GH}",
            scratch_dir=tmp_path,
            error_type="RuntimeExecutionError",
            runtime="codex",
            detail=f"detail {SECRET_DSN}",
            output_excerpt=f"line1\n{SECRET_PEM}\nline2 {SECRET_SK}",
            max_files=3,
            max_dir_bytes=64 * 1024,
        )
        assert artifact is not None
        assert artifact.parent == tmp_path / "logs" / "failures"

    files = sorted((tmp_path / "logs" / "failures").glob("*.log"))
    assert len(files) == 3
    content = files[-1].read_text(encoding="utf-8")
    assert "event=container_failed" in content
    assert "task_id=SH-06-2" in content
    assert "phase=code" in content
    assert "returncode=1" in content
    _assert_no_secrets(content)
    assert "[REDACTED" in content


def test_failure_diagnostics_fails_safe_when_scratch_unwritable(tmp_path: Path, caplog):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a dir", encoding="utf-8")
    logger = logging.getLogger("agent_workflow.test.failsafe")
    caplog.set_level(logging.WARNING)

    result = record_container_failure(
        logger,
        task_id="SH-06-2",
        dispatch_id="e" * 32,
        phase="test",
        returncode=2,
        duration_ms=50.0,
        stderr_tail="pytest failed",
        scratch_dir=blocked / "logs_parent",
        error_type="RuntimeExecutionError",
    )
    assert result is None
    assert any(r.msg.startswith("container_failed") for r in caplog.records)
    assert any(
        "container_failure_artifact_write_failed" in r.message for r in caplog.records
    )


@pytest.mark.parametrize("mode", ["exit", "timeout"])
def test_docker_reviewer_emits_container_failed_and_writes_redacted_artifact(
    tmp_path: Path, caplog, mode: str
):
    bundle = tmp_path / "reviews" / "attempt-rev-1" / "review_bundle.json"
    bundle.parent.mkdir(parents=True)
    bundle.write_text("{}", encoding="utf-8")

    agent = AgentSettings(
        id="claude-reviewer",
        runtime="claude",
        provider="anthropic",
        model="claude-sonnet-4-6",
        credential="reviewer-auth",
        image="sha256:" + "1" * 64,
        enabled=True,
    )
    cred = CredentialSettings(
        id="reviewer-auth",
        kind="agent-auth",
        env="ANTHROPIC_API_KEY",
        purpose="reviewer",
    )
    secret_stderr = f"review failed: {SECRET_BEARER} {SECRET_GH} {SECRET_DSN}"

    def fake_runner(cmd, **_kwargs):
        if mode == "timeout":
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=30, stderr=secret_stderr)
        return subprocess.CompletedProcess(cmd, 2, "", secret_stderr)

    executor = EphemeralDockerReviewExecutor(
        agents=(agent,),
        credentials=(cred,),
        timeout_seconds=30,
        runner=fake_runner,
        environ={"ANTHROPIC_API_KEY": "synthetic-key"},
    )
    req = ReviewExecutionRequest(
        attempt_id="attempt-rev-1",
        task_id="SH-06-2",
        reviewed_head_sha="a" * 40,
        review_round=1,
        bundle_path=bundle,
        runtime_spec=RuntimeSpec("claude", "anthropic", "claude-sonnet-4-6", "high"),
    )

    caplog.set_level(logging.ERROR)
    with pytest.raises(RuntimeContractError):
        executor.execute(req)

    events = [
        r for r in caplog.records if getattr(r, "event", None) == "container_failed"
    ]
    assert len(events) == 1
    rec = events[0]
    assert rec.task_id == "SH-06-2"  # type: ignore[attr-defined]
    assert rec.phase == "review"  # type: ignore[attr-defined]
    assert rec.returncode == (124 if mode == "timeout" else 2)  # type: ignore[attr-defined]
    assert isinstance(rec.duration_ms, float)  # type: ignore[attr-defined]
    _assert_no_secrets(rec.stderr_tail)  # type: ignore[attr-defined]
    jsonl = json.loads(JsonlFormatter().format(rec))
    assert jsonl["event"] == "container_failed"
    assert jsonl["phase"] == "review"
    assert jsonl["returncode"] == (124 if mode == "timeout" else 2)

    failure_files = list((tmp_path / "logs" / "failures").glob("SH-06-2_review_*.log"))
    assert len(failure_files) == 1
    artifact_text = failure_files[0].read_text(encoding="utf-8")
    assert "phase=review" in artifact_text
    assert f"timed_out={'true' if mode == 'timeout' else 'false'}" in artifact_text
    _assert_no_secrets(artifact_text)


@pytest.mark.parametrize("phase", ["code", "test", "publish"])
def test_docker_runtime_emits_container_failed_and_writes_redacted_artifact(
    tmp_path: Path, monkeypatch, caplog, phase: str
):
    monkeypatch.setattr(docker_runtime, "validate_sandbox_state_dir", lambda p: p)
    fence_dir = tmp_path / "fences"
    fence_dir.mkdir()
    pem_file = tmp_path / "app.pem"
    pem_file.write_text("not-a-real-key", encoding="utf-8")

    trusted_img = "sha256:" + "1" * 64
    runtime_img = "sha256:" + "2" * 64
    config = WorkerSettings(
        repository="builacviet/agent-workflow",
        app_id=1,
        installation_id=2,
        app_slug="fixture-app",
        bot_id=123,
        pem=str(pem_file),
        scratch=str(tmp_path),
        runtime="codex",
        provider="openai",
        model="gpt-6-luna",
        trusted_git_image_id=trusted_img,
        agent_runtime_image_id=runtime_img,
        codex_auth_volume="codex-auth",
    )
    dispatch = Mock()
    dispatch.is_pre_launch.return_value = False
    dispatch.retire_pre_launch.return_value = None
    sb = SandboxManager(fence_dir)
    sb.record_engine("d" * 32, "unix:///fixture.sock", "fixture-daemon-a")

    rt = DockerRuntime(
        config,
        dispatch=dispatch,
        leadership_guard=lambda: True,
        sandbox=sb,
    )
    monkeypatch.setattr(
        docker_runtime, "_selected_host", lambda: "unix:///fixture.sock"
    )
    monkeypatch.setattr(docker_runtime, "_assert_selected_host", lambda _h: None)
    monkeypatch.setattr(docker_runtime, "_assert_daemon", lambda _d: None)
    monkeypatch.setattr(sandbox, "_local_image", lambda img, **_kw: img)
    monkeypatch.setattr(sandbox, "_docker_invocation", lambda args: (args, {}))

    class FailingPopen:
        def __init__(self, invocation, env, stdin, stdout, stderr):
            self.returncode = 3
            self._stdout = stdout

        def communicate(self, data, timeout=None):
            self._stdout.write(
                f"container stderr failure: {SECRET_BEARER} {SECRET_SK} {SECRET_DSN}".encode()
            )
            return b"", b""

        def kill(self):
            pass

        def wait(self, timeout=None):
            return self.returncode

    monkeypatch.setattr(subprocess, "Popen", FailingPopen)

    claim = DispatchClaim(
        dispatch_id="d" * 32,
        task_id="SH-06-2",
        input_sha="a" * 40,
        deadline=time.time() + 120,
        round_number=0,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    stage_dir = tmp_path / "stage"
    stage_dir.mkdir()
    prompt = (
        json.dumps(
            {
                "app_id": 1,
                "installation_id": 2,
                "app_slug": "fixture-app",
                "bot_id": 123,
            }
        )
        if phase == "publish"
        else "prompt"
    )
    plan = (
        docker_runtime._BUILTIN_RUNTIMES["codex"].expected_plan("gpt-6-luna", None)
        if phase == "code"
        else None
    )
    if phase == "code":
        monkeypatch.setattr(
            docker_runtime,
            "codex_auth_mount_args",
            lambda *_a: ["--env", "CODEX_HOME=/home/coder/.codex"],
        )

    caplog.set_level(logging.ERROR)
    with pytest.raises(RuntimeExecutionError):
        rt.run_stage(claim, stage_dir, phase, prompt, code_plan=plan)

    events = [
        r for r in caplog.records if getattr(r, "event", None) == "container_failed"
    ]
    assert len(events) == 1
    rec = events[0]
    assert rec.task_id == "SH-06-2"  # type: ignore[attr-defined]
    assert rec.dispatch_id == "d" * 32  # type: ignore[attr-defined]
    assert rec.phase == phase  # type: ignore[attr-defined]
    assert rec.returncode == 3  # type: ignore[attr-defined]
    _assert_no_secrets(rec.stderr_tail)  # type: ignore[attr-defined]

    failure_files = list(
        (tmp_path / "logs" / "failures").glob(f"SH-06-2_{phase}_*.log")
    )
    assert len(failure_files) == 1
    artifact_text = failure_files[0].read_text(encoding="utf-8")
    assert f"phase={phase}" in artifact_text
    assert "returncode=3" in artifact_text
    _assert_no_secrets(artifact_text)


def test_agent_runtime_executors_and_cli_log_container_failed(
    tmp_path: Path, monkeypatch, caplog
):
    auth = tmp_path / "codex_auth"
    auth.mkdir()
    (auth / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(auth))
    monkeypatch.setenv("WFC_PLUGIN_MODEL", "gpt-6-luna")
    monkeypatch.delenv("WFC_PLUGIN_EFFORT", raising=False)

    monkeypatch.setattr(
        codex_executor.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(
            returncode=7, stderr=f"boom {SECRET_SK} {SECRET_DSN}"
        ),
    )
    req = ExecuteAgentRequest(
        WIRE_VERSION,
        "c" * 32,
        "b" * 40,
        AgentSpec("codex", "openai", "gpt-6-luna", None),
        "dev",
        "prompt",
        time.time() + 60,
    )
    caplog.set_level(logging.ERROR)
    with pytest.raises(RuntimeExecutionError):
        codex_executor.CodexCliExecutor().execute(req)
    events = [
        r for r in caplog.records if getattr(r, "event", None) == "container_failed"
    ]
    assert len(events) == 1
    assert events[0].dispatch_id == "c" * 32  # type: ignore[attr-defined]
    assert events[0].phase == "code"  # type: ignore[attr-defined]
    assert events[0].returncode == 7  # type: ignore[attr-defined]
    _assert_no_secrets(events[0].stderr_tail)  # type: ignore[attr-defined]

    # agent_runtime.interfaces.cli.run timeout / nonzero exit
    caplog.clear()
    monkeypatch.setattr(
        agent_cli.subprocess,
        "run",
        Mock(
            side_effect=subprocess.TimeoutExpired(
                "pytest", 5, stderr=f"err {SECRET_GH}"
            )
        ),
    )
    assert agent_cli.run(["python", "-m", "pytest"], phase="test") == 124
    cli_events = [
        r for r in caplog.records if getattr(r, "event", None) == "container_failed"
    ]
    assert len(cli_events) == 1
    assert cli_events[0].phase == "test"  # type: ignore[attr-defined]
    assert cli_events[0].returncode == 124  # type: ignore[attr-defined]
    _assert_no_secrets(cli_events[0].stderr_tail)  # type: ignore[attr-defined]

    # agent_runtime.interfaces.cli.run non-zero exit
    caplog.clear()
    monkeypatch.setattr(
        agent_cli.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(
            returncode=5, stderr=f"test fail {SECRET_SK}"
        ),
    )
    assert agent_cli.run(["python", "-m", "pytest"], phase="test") == 5
    nz_events = [
        r for r in caplog.records if getattr(r, "event", None) == "container_failed"
    ]
    assert len(nz_events) == 1
    assert nz_events[0].returncode == 5  # type: ignore[attr-defined]
    _assert_no_secrets(nz_events[0].stderr_tail)  # type: ignore[attr-defined]

    # Agy & Gemini executors container_failed
    agy_dir = tmp_path / ".gemini"
    agy_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("WFC_PLUGIN_RUNTIME", "agy")
    monkeypatch.setenv("WFC_PLUGIN_MODEL", "gemini-4-hydrogen")
    monkeypatch.setenv("WFC_PLUGIN_EFFORT", "high")
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(returncode=9, stderr=f"agy err {SECRET_GH}"),
    )
    agy_req = ExecuteAgentRequest(
        WIRE_VERSION,
        "d" * 32,
        "b" * 40,
        AgentSpec("agy", "google", "gemini-4-hydrogen", "high"),
        "dev",
        "prompt",
        time.time() + 60,
    )
    caplog.clear()
    with pytest.raises(RuntimeExecutionError):
        agy_executor.AgyCliExecutor().execute(agy_req)
    agy_events = [
        r for r in caplog.records if getattr(r, "event", None) == "container_failed"
    ]
    assert len(agy_events) == 1
    assert agy_events[0].returncode == 9  # type: ignore[attr-defined]
    _assert_no_secrets(agy_events[0].stderr_tail)  # type: ignore[attr-defined]

    monkeypatch.setenv("WFC_PLUGIN_RUNTIME", "gemini")
    monkeypatch.setenv("WFC_PLUGIN_MODEL", "gemini-2.5-pro")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-gemini-key")
    monkeypatch.delenv("WFC_PLUGIN_EFFORT", raising=False)
    monkeypatch.setattr(
        gemini_executor.subprocess,
        "run",
        lambda *_a, **_kw: SimpleNamespace(
            returncode=11, stderr=f"gem err {SECRET_DSN}"
        ),
    )
    gem_req = ExecuteAgentRequest(
        WIRE_VERSION,
        "e" * 32,
        "b" * 40,
        AgentSpec("gemini", "google", "gemini-2.5-pro", None),
        "dev",
        "prompt",
        time.time() + 60,
    )
    caplog.clear()
    with pytest.raises(RuntimeExecutionError):
        gemini_executor.GeminiCliExecutor().execute(gem_req)
    gem_events = [
        r for r in caplog.records if getattr(r, "event", None) == "container_failed"
    ]
    assert len(gem_events) == 1
    assert gem_events[0].returncode == 11  # type: ignore[attr-defined]
    _assert_no_secrets(gem_events[0].stderr_tail)  # type: ignore[attr-defined]


def test_sandbox_run_container_redacts_pat_and_slack_tokens(monkeypatch):
    class FakePopen:
        def __init__(self, invocation, env, stdin, stdout, stderr):
            self.returncode = 2
            self._stdout = stdout

        def communicate(self, data, timeout=None):
            self._stdout.write(
                b"err github_pat_11ABC_CanarySecret xoxb-12345-CanarySlack GEMINI_API_KEY=CanaryGemini\n"
            )
            return b"", b""

        def kill(self):
            pass

        def wait(self, timeout=None):
            return self.returncode

    monkeypatch.setattr(sandbox, "_docker_invocation", lambda args: (args, {}))
    monkeypatch.setattr(subprocess, "Popen", FakePopen)

    with pytest.raises(RuntimeExecutionError) as exc_info:
        sandbox.run_container(["docker", "run"], "prompt", 30)

    msg = str(exc_info.value)
    assert "CanarySecret" not in msg
    assert "CanarySlack" not in msg
    assert "CanaryGemini" not in msg
    assert "[REDACTED_TOKEN]" in msg
    assert "GEMINI_API_KEY=[REDACTED]" in msg
