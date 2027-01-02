import pytest

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.runtime.services.transient_retry import (
    is_transient_infra_error,
    run_with_transient_retry,
)
from agent_workflow.contracts.agent_runtime import (
    WORKER_RETRY_POLICIES,
    WorkerErrorCode,
)
from agent_workflow.contracts.exceptions import BusinessRuleError


class HttpFailure(RuntimeError):
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        ConnectionError(),
        HttpFailure(429),
        HttpFailure(502),
        HttpFailure(503),
        HttpFailure(504),
        ValueError("invalid Codex receipt: Expecting value"),
    ],
)
def test_transient_whitelist(error):
    assert is_transient_infra_error(error)


@pytest.mark.parametrize(
    "error",
    [
        BusinessRuleError("no"),
        RuntimeContractError("invalid scope"),
        HttpFailure(400),
        ValueError("invalid scope"),
    ],
)
def test_non_transient_and_contract_errors_fail_closed(error):
    assert not is_transient_infra_error(error)


def test_retry_checks_fences_then_sleeps_before_each_retry():
    calls = []
    attempts = 0

    def operation():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("temporary")
        return "ok"

    result = run_with_transient_retry(
        operation,
        phase="prepare",
        delays_s=(5, 15),
        require_leadership=lambda: calls.append("leadership"),
        check_budget=lambda: calls.append("budget"),
        sleep=lambda delay: calls.append(delay),
    )

    assert result == "ok"
    assert calls == [
        "leadership",
        "budget",
        5.0,
        "leadership",
        "budget",
        "leadership",
        "budget",
        15.0,
        "leadership",
        "budget",
    ]


def test_retry_stops_when_budget_check_fails():
    calls = 0

    def check_budget():
        nonlocal calls
        calls += 1
        raise TimeoutError("deadline")

    with pytest.raises(TimeoutError, match="deadline"):
        run_with_transient_retry(
            lambda: (_ for _ in ()).throw(ConnectionError("temporary")),
            phase="code",
            delays_s=(5,),
            require_leadership=lambda: None,
            check_budget=check_budget,
            sleep=lambda _delay: pytest.fail("must not sleep after deadline"),
        )
    assert calls == 1


def test_retry_does_not_retry_business_failure():
    attempts = 0

    def operation():
        nonlocal attempts
        attempts += 1
        raise BusinessRuleError("ineligible")

    with pytest.raises(BusinessRuleError):
        run_with_transient_retry(
            operation,
            phase="publish",
            delays_s=(5, 15),
            require_leadership=lambda: None,
            check_budget=lambda: None,
            sleep=lambda _delay: None,
        )
    assert attempts == 1


def test_httpx_transport_error_is_classified_as_transient() -> None:
    import httpx

    assert is_transient_infra_error(httpx.ReadTimeout("socket timeout"))
    assert is_transient_infra_error(httpx.ConnectError("connection reset"))


def test_retry_emits_structured_phase_transient_retry_log(caplog) -> None:
    import logging

    attempts = 0

    def operation():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("network blip")
        return "recovered"

    with caplog.at_level(
        logging.WARNING,
        logger="agent_workflow.application.runtime.services.transient_retry",
    ):
        result = run_with_transient_retry(
            operation,
            phase="publish",
            delays_s=(5, 15),
            require_leadership=lambda: None,
            check_budget=lambda: None,
            sleep=lambda _delay: None,
        )

    assert result == "recovered"
    records = [r for r in caplog.records if r.message == "phase_transient_retry"]
    assert len(records) == 1
    assert records[0].phase == "publish"
    assert records[0].attempt == 1
    assert records[0].delay_s == 5.0
    assert records[0].error_type == "ConnectionError"


def test_code_retry_guards_stop_on_diff_change_or_leadership_loss() -> None:
    # Empty codex receipt retries only when workspace digest is unchanged.
    empty_err = ValueError("invalid Codex receipt: Expecting value")
    assert is_transient_infra_error(empty_err)
    attempts = 0

    def run_changed_diff():
        nonlocal attempts
        attempts += 1
        raise empty_err

    with pytest.raises(ValueError, match="invalid Codex receipt"):
        run_with_transient_retry(
            run_changed_diff,
            phase="code",
            delays_s=(5,),
            require_leadership=lambda: None,
            check_budget=lambda: None,
            sleep=lambda _delay: pytest.fail("must not sleep when diff changed"),
            retryable=lambda _exc: False,
        )
    assert attempts == 1

    # Timeout concurrent with leadership loss must not retry.
    with pytest.raises(PermissionError, match="leadership lost"):
        run_with_transient_retry(
            lambda: (_ for _ in ()).throw(TimeoutError("phase timeout")),
            phase="code",
            delays_s=(5,),
            require_leadership=lambda: (_ for _ in ()).throw(
                PermissionError("leadership lost")
            ),
            check_budget=lambda: None,
            sleep=lambda _delay: pytest.fail("must not sleep after lock loss"),
        )


def test_publish_reconcile_before_retry_avoids_duplicate_push_and_pr() -> None:
    from agent_workflow.domain.states import WorkflowStatus
    from agent_workflow.workers.trusted_git.application.contracts import (
        Change,
        PublicationReceipt,
        PublicationSelection,
        PublishContext,
        PublishRequest,
    )
    from agent_workflow.workers.trusted_git.application.publish import PublishUseCase

    base_sha = "1" * 40
    remote_sha = "2" * 40

    class _FakeWorkspace:
        def __init__(self, *, remote: str | None, matches: bool) -> None:
            self._remote = remote
            self._matches = matches
            self.committed = False
            self.pushed = False

        def collect(self, input_sha, paths):
            return (Change("src/a.py", b"x = 1\n", "100644"),)

        def stage(self, entries):
            self.staged = entries

        def commit(self, task_id):
            self.committed = True
            return "3" * 40

        def push(self, branch):
            self.pushed = True

        def remote_head(self, branch):
            return self._remote

        def matches_staged_tree(self, sha):
            return self._matches and sha == self._remote

    class _FakeClient:
        def __init__(self, selection: PublicationSelection | None) -> None:
            self._selection = selection
            self.published: list[tuple] = []

        def select(self, branch):
            return self._selection

        def publish(self, selected, branch, title, body):
            self.published.append((selected, branch, title))
            return PublicationReceipt(
                number=selected.number if selected else 99,
                url="https://github.com/builacviet/agent-workflow/pull/99",
            )

    context = PublishContext(
        task_id="SH-OPT-3",
        repository="builacviet/agent-workflow",
        branch="task/SH-OPT-3",
        base_sha=base_sha,
        context_paths=("src/a.py",),
        title="SH-OPT-3",
        status=WorkflowStatus.IN_PROGRESS,
        completed_review_rounds=0,
        current_head_sha=None,
    )
    request = PublishRequest(
        context=context,
        input_sha=base_sha,
        write_paths=("src/a.py", ".handoff/SH-OPT-3.md"),
        handoff_path=".handoff/SH-OPT-3.md",
        test_summary="pytest ok",
    )

    def _verify_after_prior_push(repo, branch, base, head):
        if head == base_sha:
            raise RuntimeContractError("remote branch already moved past input_sha")
        verified.append(head)

    # Case A: remote already pushed matching tree & PR exists -> no commit/push, updates existing PR
    ws_existing = _FakeWorkspace(remote=remote_sha, matches=True)
    client_existing = _FakeClient(PublicationSelection(number=42))
    verified: list[str] = []
    use_case = PublishUseCase(
        workspace=ws_existing,
        client=client_existing,
        writable=lambda path, paths: True,
        verify=_verify_after_prior_push,
    )
    result = use_case.execute(request)
    assert result.head_sha == remote_sha
    assert not ws_existing.pushed
    assert verified == [remote_sha]
    assert client_existing.published[0][0] == PublicationSelection(number=42)

    # Case B: remote already pushed matching tree & PR missing -> no push, creates 1 PR
    ws_no_pr = _FakeWorkspace(remote=remote_sha, matches=True)
    client_no_pr = _FakeClient(None)
    result_no_pr = PublishUseCase(
        workspace=ws_no_pr,
        client=client_no_pr,
        writable=lambda path, paths: True,
        verify=_verify_after_prior_push,
    ).execute(request)
    assert result_no_pr.head_sha == remote_sha
    assert not ws_no_pr.pushed
    assert client_no_pr.published[0][0] is None

    # Case C: remote moved to a different tree -> fail closed
    ws_diverged = _FakeWorkspace(remote=remote_sha, matches=False)
    with pytest.raises(RuntimeContractError, match="remote branch diverged"):
        PublishUseCase(
            workspace=ws_diverged,
            client=_FakeClient(None),
            writable=lambda path, paths: True,
            verify=_verify_after_prior_push,
        ).execute(request)


def test_business_rule_error_takes_precedence_over_codex_receipt_substring() -> None:
    err = BusinessRuleError("invalid Codex receipt: Expecting value")
    assert not is_transient_infra_error(err)


def test_phase_cleanup_runs_between_retry_attempts() -> None:
    from agent_workflow.application.runtime.services.agent_execution import _phase

    events: list[str] = []

    class _FakeEngine:
        def require_leadership(self) -> None:
            pass

        def assert_engine(self, dispatch_id: str) -> None:
            pass

        def stop(self, dispatch_id: str) -> None:
            events.append(f"stop:{dispatch_id}")

    engine = _FakeEngine()
    attempts = 0

    def run_attempt() -> str:
        nonlocal attempts
        with _phase(engine, "disp-1"):
            attempts += 1
            events.append(f"attempt:{attempts}")
            if attempts == 1:
                raise ConnectionError("docker blip")
            return "ok"

    result = run_with_transient_retry(
        run_attempt,
        phase="publish",
        delays_s=(5, 15),
        require_leadership=lambda: None,
        check_budget=lambda: None,
        sleep=lambda delay: events.append(f"sleep:{delay}"),
    )
    assert result == "ok"
    assert events == [
        "attempt:1",
        "stop:disp-1",
        "sleep:5.0",
        "attempt:2",
        "stop:disp-1",
    ]


def test_real_git_workspace_collect_stage_commit_is_idempotent_across_retries(
    tmp_path,
) -> None:
    from agent_workflow.workers.trusted_git.infrastructure.repository import (
        GitWorkspace,
        git,
    )

    repo = tmp_path / "repo"
    source = tmp_path / "source"
    repo.mkdir()
    source.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "Bot")
    git(repo, "config", "user.email", "bot@example.com")
    (repo / "a.py").write_bytes(b"X = 1\n")
    git(repo, "add", "a.py")
    git(repo, "-c", "commit.gpgsign=false", "commit", "-m", "init")
    base_sha = git(repo, "rev-parse", "HEAD").decode().strip()

    # Worker modifies a.py in source
    (source / "a.py").write_bytes(b"X = 2\n")

    class _FakeApp:
        def identity(self):
            return ("Bot", "bot@example.com")

    ws = GitWorkspace(_FakeApp(), tmp_path)

    # Attempt 1: collect -> stage -> commit
    entries1 = ws.collect(base_sha, ("a.py",))
    ws.stage(entries1)
    sha1 = ws.commit("SH-OPT-3")

    # Attempt 2 on same workspace (simulating retry after transient push/PR error):
    # collect() must cleanly reset baseline/, and commit() must return the same HEAD SHA
    entries2 = ws.collect(base_sha, ("a.py",))
    ws.stage(entries2)
    sha2 = ws.commit("SH-OPT-3")

    assert sha1 == sha2
    assert len(sha1) == 40


@pytest.mark.parametrize(
    "message",
    [
        "Gemini execution failed: Error: exception TypeError: fetch failed sending request",
        "upstream ECONNRESET while streaming response",
        "Connection reset by peer",
        "HTTP 503 Server Unavailable",
        "502 Bad Gateway from upstream",
        "504 Gateway Timeout",
    ],
)
def test_transient_network_substrings_are_retryable(message: str) -> None:
    assert is_transient_infra_error(RuntimeError(message))


@pytest.mark.parametrize(
    "message",
    [
        "model_not_found: fetch failed fallback must not retry",
        "invalid_request_error: bad model",
        "permission denied by policy",
        "401 unauthorized token",
        "403 forbidden",
    ],
)
def test_non_transient_auth_and_model_errors_fail_closed(message: str) -> None:
    assert not is_transient_infra_error(RuntimeError(message))


@pytest.mark.parametrize("code", list(WorkerErrorCode))
def test_typed_policy_overrides_message_and_caps_retries(code):
    error = RuntimeError("connection reset 503 unauthorized")
    error.error_code = code
    error.retryable = WORKER_RETRY_POLICIES[code].retryable
    assert is_transient_infra_error(error) is error.retryable
    attempts = []

    def operation():
        attempts.append(1)
        raise error

    with pytest.raises(RuntimeError):
        run_with_transient_retry(
            operation,
            phase="code",
            delays_s=(0,) * 5,
            require_leadership=lambda: None,
            check_budget=lambda: None,
            sleep=lambda _: None,
            retryable=lambda _: True,
        )
    assert len(attempts) == 1 + WORKER_RETRY_POLICIES[code].max_retries


@pytest.mark.parametrize(
    "code, flag, expected",
    [
        ("NETWORK_TRANSIENT", None, True),
        ("NETWORK_TRANSIENT", False, False),
        ("AUTH_ERROR", True, False),
        ("UNKNOWN", True, False),
        ("unknown", True, False),
        ([], True, False),
        (None, True, True),
        (None, False, False),
        (None, 1, False),
        (None, "true", False),
    ],
)
def test_partial_or_invalid_metadata_fails_closed(code, flag, expected):
    error = TimeoutError("connection reset")
    error.error_code = code
    error.retryable = flag
    assert is_transient_infra_error(error) is expected


@pytest.mark.parametrize("fence", ["leadership", "budget"])
def test_retry_rechecks_fences_after_backoff(fence):
    expired = False
    attempts = []

    def operation():
        attempts.append(1)
        raise ConnectionError("temporary")

    def guard():
        if expired:
            raise PermissionError("expired while sleeping")

    def sleep(_):
        nonlocal expired
        expired = True

    with pytest.raises(PermissionError, match="expired while sleeping"):
        run_with_transient_retry(
            operation,
            phase="code",
            delays_s=(0,),
            require_leadership=guard if fence == "leadership" else lambda: None,
            check_budget=guard if fence == "budget" else lambda: None,
            sleep=sleep,
        )
    assert attempts == [1]


@pytest.mark.parametrize("delay", [float("nan"), float("inf"), -1, True])
def test_invalid_delays_rejected_before_operation(delay):
    with pytest.raises(ValueError):
        run_with_transient_retry(
            lambda: pytest.fail("operation must not run"),
            phase="code",
            delays_s=(delay,),
            require_leadership=lambda: None,
            check_budget=lambda: None,
        )
